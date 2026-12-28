"""Repository-scoped local memory and Vercel Board adapter. Python stdlib only."""
from __future__ import annotations
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from urllib.parse import urlparse
from relevance import DECISION,fit,rank,tokens

def digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

def git(cwd, *args):
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=3,
                           env={**os.environ, "GIT_OPTIONAL_LOCKS":"0", "GIT_TERMINAL_PROMPT":"0"})
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None

def state_root():
    return Path(os.environ.get("MEM_STATE_DIR", Path.home()/".local/share/mem")).expanduser()

def repo(cwd):
    common = git(cwd,"rev-parse","--path-format=absolute","--git-common-dir")
    if not common:
        return None
    # One local journal per git common directory, shared by its worktrees.
    key = digest(str(Path(common).resolve()))[:24]
    return {"key":key,"dir":state_root()/key,"cwd":str(cwd)}

def read_config(project):
    if not project:
        return None
    p = project["dir"]/"config.json"
    if not p.is_file():
        return None
    return validate_config(json.loads(p.read_text()))

def validate_config(c):
    if not isinstance(c,dict):
        raise ValueError("invalid config")
    channel=c.get("channel","")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_/-]{0,119}",channel) or "//" in channel or channel.endswith("/"):
        raise ValueError("channel must be an explicit lower-case Board path")
    url=c.get("url")
    if url:
        u=urlparse(url)
        if u.username or u.password or u.query or u.fragment or not u.hostname or not (u.scheme=="https" or (u.scheme=="http" and u.hostname in ("127.0.0.1","localhost","::1"))):
            raise ValueError("Board URL must be HTTPS or loopback HTTP, without credentials")
        if c.get("scope") or c.get("board"):raise ValueError("choose a Board URL OR scope and board")
    else:
        for k in ("scope","board"):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,100}",str(c.get(k,""))):
                raise ValueError("explicit scope and board required")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,100}",c.get("base","main")) or ".." in c.get("base","main"):
        raise ValueError("invalid base branch")
    return c

def board_namespace(c):
    return digest(c.get("scope"),c.get("board"),c.get("url"),c["channel"])

def install_config(project,c):
    c=validate_config(c)
    project["dir"].mkdir(parents=True,exist_ok=True,mode=0o700)
    p=project["dir"]/"config.json"
    temp=p.with_suffix(".tmp")
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,"w") as f:json.dump(c,f,indent=2)
    os.replace(temp,p)
    return c

@contextmanager
def connect(project):
    project["dir"].mkdir(parents=True,exist_ok=True,mode=0o700)
    p=project["dir"]/"memory.sqlite3"
    c=sqlite3.connect(p,timeout=4)
    os.chmod(p,0o600)
    c.row_factory=sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript("""
      CREATE TABLE IF NOT EXISTS memory(id TEXT PRIMARY KEY,session TEXT NOT NULL,turn TEXT,kind TEXT NOT NULL,text TEXT NOT NULL,created REAL NOT NULL);
      CREATE TABLE IF NOT EXISTS receipts(id INTEGER PRIMARY KEY,event TEXT,session TEXT,turn TEXT,created REAL,board_status TEXT,context_chars INTEGER);
      CREATE TABLE IF NOT EXISTS board_sessions(session TEXT NOT NULL,namespace TEXT NOT NULL,task_id TEXT NOT NULL,profile TEXT NOT NULL,created REAL NOT NULL,PRIMARY KEY(session,namespace));
      CREATE TABLE IF NOT EXISTS board_cache(namespace TEXT PRIMARY KEY,fetched REAL NOT NULL,error TEXT,payload TEXT,read REAL);
      CREATE VIRTUAL TABLE IF NOT EXISTS memory_index USING fts5(terms);
      CREATE TABLE IF NOT EXISTS git_tracker(base TEXT PRIMARY KEY,head TEXT NOT NULL,checked REAL NOT NULL);
      CREATE TABLE IF NOT EXISTS git_events(base TEXT NOT NULL,sha TEXT NOT NULL,subject TEXT NOT NULL,committed REAL NOT NULL,observed REAL NOT NULL,shared REAL,PRIMARY KEY(base,sha));
    """)
    if "relevance" not in [r["name"] for r in c.execute("PRAGMA table_info(receipts)")]:
        try:c.execute("ALTER TABLE receipts ADD COLUMN relevance TEXT")
        except sqlite3.OperationalError:pass  # another hook added it first
    try:
        yield c
        c.commit()
    except BaseException:
        c.rollback()
        raise
    finally:
        c.close()

SENSITIVE = re.compile(r"(?i)(?:sk_(?:live|test)_[A-Za-z0-9]+|sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|AIza[A-Za-z0-9_-]{25,}|xox[baprs]-[A-Za-z0-9-]+|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|-----BEGIN .*? PRIVATE KEY-----|(?:api[_ -]?key|access[_ -]?token|password|secret|authorization|contraseña)\s*[:=]\s*[^\s,;]+)")
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")

def clean(s,cap=1200):
    s=str(s or "")[:cap*4]
    s=SENSITIVE.sub("[redacted]",s)
    s=EMAIL.sub("[email removed]",s)
    s=re.sub(r"(?i)https?://[^\s]+", "[url removed]",s)
    s=re.sub(r"(?m)(?:/Users/|/home/)[^\s]+","[local path removed]",s)
    return s.strip()[:cap]

def owner_text(raw):
    s=str(raw or "").strip()
    if s.startswith(("# AGENTS.md","<environment_context>","<subagent","<system","<task-notification")) or ("# Overview" in s and "hyperpersonalized suggestions" in s):
        return ""
    if "## My request:" in s:s=s.split("## My request:",1)[1]
    if "<send_user_message_question_reply>" in s:
        answers=[]
        for m in re.finditer(r'"answer"\s*:\s*("(?:\\.|[^"\\])*")',s):
            try:answers.append(json.loads(m[1]))
            except ValueError:pass
        s="\n".join(answers)
    return clean(s)

def native_origin(d):
    """Use only the bounded native session header, never transcript chat text.
    Unknown clients stay explicitly unverified. A known worker/agent-created
    thread is not a source of owner decisions by default.
    """
    path=d.get("transcript_path");sid=str(d.get("session_id",""))
    if not path or not re.fullmatch(r"[0-9a-f-]{36}",sid):return "user_role_unverified"
    try:
        p=Path(path).expanduser().resolve()
        base=Path(os.environ.get("CODEX_HOME",Path.home()/".codex")).expanduser().resolve()
        if not p.is_relative_to(base/"sessions") or not p.name.endswith("-"+sid+".jsonl"):return "user_role_unverified"
        with p.open("rb") as f:m=json.loads(f.readline(131072))
        if m.get("type")!="session_meta" or m.get("payload",{}).get("id")!=sid:return "user_role_unverified"
        source=m["payload"].get("thread_source")
        if source and source!="user":return "non_owner_thread"
        return "native_user_role" if source=="user" and m["payload"].get("source")!="exec" else "user_role_unverified"
    except (OSError,ValueError,KeyError):return "user_role_unverified"

def remember(c,session,turn,text,kind="user_prompt"):
    # User-role content is not authenticated authorization. Never elevate historical approvals.
    s=owner_text(text)
    if not s:return False
    ident=digest(session,turn,kind,s)
    return bool(c.execute("INSERT OR IGNORE INTO memory VALUES(?,?,?,?,?,?)",(ident,session,turn,kind,s,time.time())).rowcount)

DECISION_KINDS={"explicit_decision":2.5,"agent_recorded_decision":2.0}

def sync_index(c):
    """Index rows the inverted index has not seen, including ones written by an older Mem."""
    last=c.execute("SELECT rowid FROM memory_index ORDER BY rowid DESC LIMIT 1").fetchone()
    for r in c.execute("SELECT rowid,text FROM memory WHERE rowid>?",(last[0] if last else 0,)).fetchall():
        c.execute("INSERT INTO memory_index(rowid,terms) VALUES(?,?)",(r[0]," ".join(tokens(r[1]))))

def retrieve(c,query,session=None,limit=6,strict=False):
    """Search the whole journal. strict (automatic injection) skips `session`, whose text the
    agent already has, and requires stronger evidence of relevance than an explicit search."""
    sync_index(c)
    terms=sorted(set(tokens(query)))[:60]
    total=c.execute("SELECT count(*) FROM memory").fetchone()[0]
    if not terms or not total:return []
    df={t:c.execute("SELECT count(*) FROM memory_index WHERE memory_index MATCH ?",('"'+t+'"',)).fetchone()[0] for t in terms}
    found=[t for t in terms if df[t]]
    if not found:return []
    rows=c.execute("""SELECT m.id,m.session,m.kind,m.text,m.created,memory_index.terms FROM memory_index JOIN memory m ON m.rowid=memory_index.rowid
      WHERE memory_index MATCH ? ORDER BY memory_index.rank LIMIT 200""",(" OR ".join('"'+t+'"' for t in found),)).fetchall()
    docs=[];seen=set()
    for r in sorted(rows,key=lambda r:r["created"],reverse=True):
        # The same instruction repeated in several sessions is one memory: keep the newest.
        if (strict and r["session"]==session) or r["terms"] in seen:continue
        seen.add(r["terms"])
        weight=DECISION_KINDS.get(r["kind"]) or (1.5 if DECISION.search(r["text"]) else 1.0)
        docs.append(({k:r[k] for k in ("id","session","kind","text","created")},r["terms"].split(),weight))
    return [item for _,item in rank(query,docs,df,total,strict)][:max(1,min(limit,20))]

def candidates(c,query,session,limit=60):
    """Wide net for a model to judge: loose lexical hits, then stated choices, then recent prompts."""
    rows=[dict(r) for r in c.execute("SELECT id,session,kind,text,created FROM memory WHERE session!=? ORDER BY created DESC LIMIT 2000",(session,))]
    stated=[r for r in rows if r["kind"] in DECISION_KINDS or DECISION.search(r["text"])]
    out={}
    for source,cap in ((retrieve(c,query,limit=20),20),(stated,limit-10),(rows,limit)):
        for r in source:
            if len(out)>=cap:break
            if r["session"]!=session:out.setdefault(r["text"],r)
    return list(out.values())

def session_decisions(c,session,limit=3):
    """This session's own stated choices, for restoring after its context was compacted."""
    rows=c.execute("SELECT kind,text,created FROM memory WHERE session=? ORDER BY created DESC LIMIT 200",(session,))
    return [dict(r) for r in rows if r["kind"] in DECISION_KINDS or DECISION.search(r["text"])][:limit]

def session_profile(session,agent=None):
    """One stable Board profile per native session, and one per subagent inside it."""
    base="mem-"+digest(session)[:12]
    return base+"-"+digest(agent)[:6] if agent else base

def profile_allowed(profile,session,agent=None):
    base=session_profile(session)
    if agent:return profile==session_profile(session,agent)
    # Without an agent id the caller may be the parent, or a subagent on a client that does not say which.
    return profile==base or bool(re.fullmatch(re.escape(base)+"-[0-9a-f]{6}",str(profile)))

def snapshot(cwd,base):
    ref="refs/remotes/origin/"+base
    head=git(cwd,"rev-parse","HEAD")
    main=git(cwd,"rev-parse","--verify",ref)
    counts=git(cwd,"rev-list","--left-right","--count","HEAD..."+ref) if head and main else None
    return {"head":head,"cached_base":main,"ahead_behind":counts,"base":base,"branch":git(cwd,"rev-parse","--abbrev-ref","HEAD"),"note":"Cached local remote-tracking ref; not proof of current remote state."}

class BoardError(RuntimeError):pass

class Board:
    def __init__(self,config):
        self.c=validate_config(config)
    def command(self,*args,profile=None,body=None,timeout=6):
        # Exact CLI, not shell; explicit board destination, no credential extraction.
        cmd=["vercel","board",*args,"--json"]
        if self.c.get("url"):cmd+=["--url",self.c["url"]]
        else:cmd+=["--scope",self.c["scope"],"--name",self.c["board"]]
        if profile:
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}",profile):raise ValueError("invalid agent profile")
            cmd+=["--as",profile]
        # Prevent inherited Board URL/profile from selecting a different endpoint or actor.
        env={k:v for k,v in os.environ.items() if k not in ("BOARD_URL","BOARD_PROFILE","BOARD_NAME","VERCEL_ORG_ID")}
        try:r=subprocess.run(cmd,input=body,capture_output=True,text=True,timeout=timeout,env=env)
        except (OSError,subprocess.TimeoutExpired) as e:raise BoardError(type(e).__name__) from None
        if r.returncode:
            # Only error reason, not raw response, URLs or credentials.
            # Inside Claude Code the Vercel CLI prints a hint line before the JSON.
            start=re.search(r"(?m)^\{",r.stderr)
            try:reason=json.loads(r.stderr[start.start():] if start else "").get("reason","board_error")
            except (ValueError,AttributeError):reason="board_error"
            raise BoardError(str(reason)[:80])
        try:return json.loads(r.stdout)
        except ValueError:raise BoardError("invalid_json") from None
    def identity(self):
        return self.command("whoami")
    def tasks(self,limit=30,state="open"):
        x=self.command("tasks",self.c["channel"],"--state",state,"--limit",str(max(1,min(limit,50))))
        return [item["message"] for item in x.get("tasks",[]) if item.get("message",{}).get("channel")==self.c["channel"]]
    def thread(self,id):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}",str(id)):raise ValueError("invalid task id")
        x=self.command("read",str(id),"--limit","20")
        if x.get("message",{}).get("channel")!=self.c["channel"]:raise BoardError("outside_repo_channel")
        return x
    def create(self,summary,profile,key,paths=(),needs=()):
        text=clean(summary,500)
        if not text:raise ValueError("empty summary")
        paths=[p for p in paths if re.fullmatch(r"[A-Za-z0-9_./-]{1,180}",p) and not p.startswith(("/","-")) and ".." not in Path(p).parts and not re.search(r"(?i)(?:^|/)(?:\.env|secrets?|credentials?)(?:[./]|$)",p)]
        if paths:text+="\nScope: "+", ".join(paths[:12])
        for n in needs:self.thread(n)
        args=["tasks","create",self.c["channel"],"-","--no-sync","--idempotency-key",digest(self.c["channel"],key)[:40],"--label","mem=task"]
        for n in needs:args+=["--needs",str(n)]
        result=self.command(*args,body=text,profile=profile)
        return result["task"]["id"]
    def transition(self,action,id,profile,summary=None):
        self.thread(id)
        if action not in ("claim","renew","release","complete","fail","block"):raise ValueError("invalid task action")
        args=["tasks",action,str(id)]
        if action in ("claim","renew"):args+=["--lease","5m"]
        if action in ("complete","fail","block"):
            if not summary:raise ValueError("summary required")
            args+=[clean(summary,500)]
        return self.command(*args,profile=profile)
    def reply(self,id,summary,profile,key):
        self.thread(id)
        return self.command("reply",str(id),"-","--no-sync","--idempotency-key",digest(self.c["channel"],str(id),key)[:40],profile=profile,body=clean(summary,500))
    def scope_conflicts(self,paths,exclude_id=None):
        # Advisory only: Board leases are task-level, not an atomic multi-file lock.
        results=[]
        for t in self.tasks(state="claimed"):
            if str(t.get("id"))==str(exclude_id):continue
            match=re.search(r"(?m)^Scope: (.+)$",str(t.get("text","")))
            if not match:continue
            other=[x.strip() for x in match[1].split(",") if x.strip()]
            overlap=[p for p in paths if any(p==q or p.startswith(q.rstrip("/")+"/") or q.startswith(p.rstrip("/")+"/") for q in other)]
            if overlap:results.append({"task":t["id"],"overlap":overlap,"state":"claimed"})
        return results
    def post_commit(self,base,sha,subject,profile):
        text="Verified remote "+base+" commit "+sha+": "+clean(subject,250)+". Not proof of CI, deployment or acceptance."
        return self.command("post",self.c["channel"],"-","--no-sync","--label","mem.kind=git","--idempotency-key",digest(self.c["channel"],base,sha)[:40],profile=profile,body=text)
    def post_decision(self,summary,profile,key):
        return self.command("post",self.c["channel"],"-","--no-sync","--label","mem.kind=decision","--idempotency-key",digest(self.c["channel"],"decision",key)[:40],profile=profile,body=clean(summary,500))
    def recent(self,timeout=6):
        """Bounded recent threads: root task plus latest reply, sanitized."""
        x=self.command("read",self.c["channel"],"--limit","30",timeout=timeout)
        out=[]
        for t in x.get("threads",[]):
            root=t.get("message") or {};last=t.get("last") or {}
            if root.get("channel")!=self.c["channel"] or root.get("deleted"):continue
            task=root.get("task") or {};claim=task.get("claim") or {}
            item={"thread":root.get("id"),"state":task.get("state","discussion"),"summary":clean(root.get("text",""),500),"author":str((root.get("author") or {}).get("handle",""))[:100]}
            if claim:item.update(holder=str(claim.get("actor","")).rsplit("+",1)[-1][:64],until=str(claim.get("until",""))[:40])
            if last.get("text") and not last.get("deleted") and last.get("id")!=root.get("id"):item["latest_reply"]=clean(last["text"],300)
            out.append(item)
        return out
    def cached_recent(self,db,ttl=30,retry=15,stale=600,timeout=4):
        """(threads, age seconds, error). One Board read serves a burst of hooks; an outage is not re-awaited on every prompt."""
        ns=board_namespace(self.c);now=time.time()
        row=db.execute("SELECT * FROM board_cache WHERE namespace=?",(ns,)).fetchone()
        old=json.loads(row["payload"]) if row and row["payload"] else None
        age=now-row["read"] if old is not None else None
        if row and not row["error"] and old is not None and 0<=age<ttl:return old,age,None
        error=row["error"] if row and row["error"] and 0<=now-row["fetched"]<retry else None
        if not error:
            db.commit()  # Never hold a write transaction during a network read.
            try:
                fresh=self.recent(timeout)
                db.execute("INSERT OR REPLACE INTO board_cache VALUES(?,?,NULL,?,?)",(ns,time.time(),json.dumps(fresh,ensure_ascii=False),time.time()));db.commit()
                return fresh,0,None
            except BoardError as e:
                error=str(e)
                db.execute("INSERT OR REPLACE INTO board_cache VALUES(?,?,?,?,?)",(ns,time.time(),error,row["payload"] if row else None,row["read"] if row else None));db.commit()
        if old is not None and 0<=age<stale:return old,age,error
        return [],None,error
    def forget_cache(self,project):
        with connect(project) as db:db.execute("DELETE FROM board_cache WHERE namespace=?",(board_namespace(self.c),))
    def select(self,query,threads,limit=6):
        """Relevant threads, open work ahead of settled work."""
        docs=[(t,tokens(t["summary"]+" "+t.get("latest_reply","")),.5 if t["state"] in ("completed","failed","canceled","cancelled") else 1) for t in threads]
        df={}
        for _,toks,_w in docs:
            for w in set(toks):df[w]=df.get(w,0)+1
        return [t for _,t in rank(query,docs,df,max(1,len(docs)),share=.15)][:limit]
    def context(self,query,limit=6):
        return self.select(query,self.recent(),limit)

def sync_git(project,config,share=False,profile="mem-git"):
    """Archive first-parent changes only after verifying the current remote ref; never fetch or change branches."""
    cwd=project["cwd"];base=config.get("base","main")
    remote=git(cwd,"ls-remote","--heads","origin","refs/heads/"+base)
    if not remote or not re.fullmatch(r"[0-9a-f]{40,64}\s+refs/heads/"+re.escape(base),remote):
        raise ValueError("could not verify remote base; no history advanced")
    head=remote.split()[0]
    if git(cwd,"cat-file","-t",head)!="commit":raise ValueError("remote head object not local; fetch explicitly then retry")
    with connect(project) as c:
        prior=c.execute("SELECT head FROM git_tracker WHERE base=?",(base,)).fetchone()
        if prior and prior[0]!=head:
            out=git(cwd,"rev-list","--first-parent","--reverse",prior[0]+".."+head)
            # First-parent continuity guard; force pushes or history gaps fail closed.
            linear=git(cwd,"rev-list","--first-parent","--max-count=102",head)
            if not linear or prior[0] not in linear.splitlines() or not out:
                raise ValueError("remote history diverged or unavailable; no history advanced")
            shas=out.splitlines()
            if len(shas)>100:raise ValueError("history gap exceeds 100 commits; review before replay")
        elif prior:shas=[]
        else:shas=[head]  # bounded baseline; do not publish old history.
        for sha in shas:
            raw=git(cwd,"show","-s","--format=%ct%x00%s",sha)
            if not raw or "\x00" not in raw:raise ValueError("missing commit metadata")
            committed,subject=raw.split("\x00",1)
            c.execute("INSERT OR IGNORE INTO git_events VALUES(?,?,?,?,?,NULL)",(base,sha,clean(subject,250),float(committed),time.time()))
        c.execute("INSERT INTO git_tracker VALUES(?,?,?) ON CONFLICT(base) DO UPDATE SET head=excluded.head,checked=excluded.checked",(base,head,time.time()))
        c.commit()
        pending=[dict(r) for r in c.execute("SELECT * FROM git_events WHERE base=? AND shared IS NULL ORDER BY observed,committed LIMIT 100",(base,))]
    sent=0
    if share:
        b=Board(config)
        for r in pending:
            # Idempotent Board writes; if a network error occurred after a write, retry same key later.
            b.post_commit(base,r["sha"],r["subject"],profile)
            with connect(project) as c:
                c.execute("UPDATE git_events SET shared=? WHERE base=? AND sha=?",(time.time(),base,r["sha"]))
            sent+=1
    return {"verified_head":head,"new":len(shas),"shared":sent,"pending":len(pending)-sent}
