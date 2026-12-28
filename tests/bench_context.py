"""Measure what the prompt hook puts in context. Usage: bench_context.py [hooks_dir] [dataset.json] [--decisions] [--big]
--decisions uses the real, billed Decision API; --big buries the labelled items under 300 newer prompts.
Run against two hook directories to compare versions. Fake Board, temporary state, no network."""
import json,os,pathlib,re,statistics,subprocess,sys,tempfile,time
here=pathlib.Path(__file__).resolve().parent
flags={a for a in sys.argv if a.startswith("--")};args=[a for a in sys.argv[1:] if a not in flags]
hooks=pathlib.Path(args[0]).resolve() if args else here.parent/"plugins/mem/hooks"
sys.path.insert(0,str(hooks))
import core,hook
if "--decisions" in flags:
    import decisions
    os.environ["AI_GATEWAY_API_KEY"]=decisions.load_key(core.state_root())
data=json.loads(pathlib.Path(args[1] if len(args)>1 else here/"fixtures/relevance.json").read_text())
CHANNEL="mem/bench"
def thread(t):
    return {"message":{"id":"task-"+t["id"],"channel":CHANNEL,"text":t["text"],"task":{"state":t["state"]},"author":{"handle":"bench"}},"last":None}
core.Board.command=lambda self,*a,**k:{"threads":[thread(t) for t in data["tasks"]]}
def shown(text,ctx):
    # A hit counts only if its opening words really reached the model.
    return json.dumps(core.clean(text)[:60],ensure_ascii=False)[1:-1] in ctx
def pct(a,b):return round(100*a/b,1) if b else None
def evaluate(long_history=False):
    with tempfile.TemporaryDirectory() as d:
        os.environ["MEM_STATE_DIR"]=d;root=pathlib.Path(d)/"repo";root.mkdir()
        subprocess.run(["git","init","-q",str(root)],check=True)
        project=core.repo(root);core.install_config(project,{"url":"http://127.0.0.1:9/api/board","channel":CHANNEL,"base":"main","decisions":"--decisions" in flags})
        with core.connect(project) as db:
            for m in data["memories"]:core.remember(db,"past-"+m["id"],"1",m["text"],"user_role_unverified")
            if "--big" in flags:
                other=json.loads((here/"fixtures/relevance.json").read_text())["memories"]
                for i in range(300):core.remember(db,"filler-"+str(i),"1",other[i%60]["text"]+" (#"+str(i)+")","user_role_unverified")
        n=dict.fromkeys("mr mg ms tr tg ts neg open_first open_n".split(),0);chars=[];rows=[]
        for c in data["cases"]:
            if long_history:
                with core.connect(project) as db:
                    for i in range(8):core.remember(db,"long-"+str(i),"1",c["prompt"]+" "+("pasted log line "+str(i)+" ")*70,"user_role_unverified")
            r=hook.run({"hook_event_name":"UserPromptSubmit","cwd":str(root),"session_id":"case-"+c["id"],"prompt":c["prompt"]})
            ctx=r.get("hookSpecificOutput",{}).get("additionalContext","")
            with core.connect(project) as db:db.execute("DELETE FROM memory WHERE session LIKE 'case-%' OR session LIKE 'long-%'")
            if hasattr(core,"sync_index"):
                with core.connect(project) as db:db.execute("DELETE FROM memory_index WHERE rowid NOT IN (SELECT rowid FROM memory)")
            ms={m["id"] for m in data["memories"] if shown(m["text"],ctx)};ts={t["id"] for t in data["tasks"] if shown(t["text"].split("\n")[0],ctx)}
            rm=set(c["relevant_memories"]);rt=set(c["relevant_tasks"])
            n["mr"]+=len(rm);n["mg"]+=len(rm&ms);n["ms"]+=len(ms);n["tr"]+=len(rt);n["tg"]+=len(rt&ts);n["ts"]+=len(ts)
            if not rm and not rt:n["neg"]+=bool(ms or ts)
            chars.append(len(ctx));rows.append({"id":c["id"],"missed":sorted(rm-ms)+sorted(rt-ts),"extra":len(ms-rm)+len(ts-rt)})
        modes={}
        if "--decisions" in flags:
            with core.connect(project) as db:
                for (m,) in db.execute("SELECT relevance FROM receipts"):
                    k=(m or "none").split(":")[0] if (m or "").startswith("decision") else (m or "lexical (paused)");modes[k]=modes.get(k,0)+1
                ms=sorted(int(m[13:-2]) for (m,) in db.execute("SELECT relevance FROM receipts WHERE relevance LIKE 'decision%'"))
            modes["p50_ms"],modes["p90_ms"]=ms[len(ms)//2],ms[int(len(ms)*.9)]
        negatives=sum(not c["relevant_memories"] and not c["relevant_tasks"] for c in data["cases"])
        return {"memory_recall":pct(n["mg"],n["mr"]),"memory_precision":pct(n["mg"],n["ms"]),"task_recall":pct(n["tg"],n["tr"]),"task_precision":pct(n["tg"],n["ts"]),
            "irrelevant_items_per_prompt":round(sum(r["extra"] for r in rows)/len(rows),2),"unrelated_prompts_with_noise":str(n["neg"])+"/"+str(negatives),"mean_chars":round(statistics.mean(chars)),**({"modes":modes} if modes else {})},rows
if __name__=="__main__":
    normal,rows=evaluate()
    if flags&{"--decisions","--big"}:print(json.dumps(normal,indent=1));sys.exit()
    long,_=evaluate(True)
    print(json.dumps({"normal":normal,"long_history_task_recall":long["task_recall"],"long_history_mean_chars":long["mean_chars"]},indent=1))
    if "--rows" in sys.argv:print(json.dumps(rows))
