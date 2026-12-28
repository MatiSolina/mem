"""Optional relevance judge: Vercel AI Gateway Decision API. Opt-in per repository; the caller falls back to lexical."""
import json,os,queue,re,threading,time,urllib.error,urllib.request

URL="https://ai-gateway.vercel.sh/v1/decisions"
MODEL="openai/gpt-6-luna-decisions"
BATCH=20

class DecisionError(RuntimeError):pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a):return None  # never forward the key elsewhere

def load_key(root):
    key=os.environ.get("AI_GATEWAY_API_KEY","").strip()
    if key:return key
    try:return (root/"gateway.key").read_text().strip()
    except OSError:return ""

def save_key(root,key):
    key=key.strip()
    if not re.fullmatch(r"[\x21-\x7e]{16,512}",key):raise ValueError("expected one AI Gateway API key on stdin")
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd=os.open(root/"gateway.key",os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,"w") as f:f.write(key)
    os.chmod(root/"gateway.key",0o600)

def post(body,key,timeout):
    req=urllib.request.Request(URL,json.dumps(body).encode(),{"Authorization":"Bearer "+key,"Content-Type":"application/json","User-Agent":"mem"})
    try:
        with urllib.request.build_opener(NoRedirect).open(req,timeout=timeout) as r:return json.loads(r.read(1<<20))
    except urllib.error.HTTPError as e:raise DecisionError("http_"+str(e.code)) from None
    except (OSError,ValueError) as e:raise DecisionError("timeout" if "timed out" in str(e) else type(e).__name__) from None

ASK={"memory":"Would this earlier user message from the same repository change or inform how an agent should carry out the new request? Answer yes only for a constraint, decision or fact that applies to it, not for merely sharing a topic or words. Earlier message: ",
     "task":"Is this shared task about the same piece of work as the new request, so that the agent should know about it before starting? Sharing a broad area is not enough. Task: "}

def judge(prompt,items,key,model=MODEL,timeout=1.5):
    """items: [(id, "memory"|"task", text)]. Returns {id: probability}. All or nothing within `timeout` seconds."""
    if not key:raise DecisionError("no_key")
    if not items:return {}
    def ask(batch):
        answers=post({"model":model,"input":"New request to a coding agent: "+prompt,
            "questions":[{"type":"predicate","name":"q"+str(i),"instructions":ASK[kind]+json.dumps(text,ensure_ascii=False)} for i,(_,kind,text) in enumerate(batch)],
            "providerOptions":{"gateway":{"zeroDataRetention":True}}},key,timeout).get("answers")
        if not isinstance(answers,list) or len(answers)!=len(batch):raise DecisionError("bad_answer")
        # A refusal carries no probability: treat the item as not relevant.
        return {item[0]:float(a.get("probability") or 0) for item,a in zip(batch,answers)}
    batches=[items[i:i+BATCH] for i in range(0,len(items),BATCH)];done=queue.Queue();out={};end=time.monotonic()+timeout
    def work(batch):
        try:done.put(ask(batch))
        except DecisionError as e:done.put(e)
        except Exception:done.put(DecisionError("bad_answer"))
    # Daemon threads: the interpreter does not wait for a hung request when the hook exits.
    for batch in batches:threading.Thread(target=work,args=(batch,),daemon=True).start()
    for _ in batches:
        try:result=done.get(timeout=max(0,end-time.monotonic()))
        except queue.Empty:raise DecisionError("timeout") from None
        if isinstance(result,DecisionError):raise result
        out.update(result)
    return out
