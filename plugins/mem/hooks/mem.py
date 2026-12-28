#!/usr/bin/env python3
"""Explicit local owner/agent actions. No cloud publication without configured Board."""
import argparse,json,sys
from core import *
import decisions
def main():
    p=argparse.ArgumentParser(description="Mem: repository memory + Vercel Board")
    sub=p.add_subparsers(dest="cmd",required=True)
    i=sub.add_parser("init");i.add_argument("--scope");i.add_argument("--board");i.add_argument("--url");i.add_argument("--channel",required=True);i.add_argument("--base",default="main");i.add_argument("--auto-task",action="store_true");i.add_argument("--decisions",action="store_true")
    de=sub.add_parser("decisions",help="AI Gateway Decision API relevance: on, off, or key (read from stdin)");de.add_argument("action",choices=("on","off","key"))
    sub.add_parser("status");sub.add_parser("tasks")
    gs=sub.add_parser("git-sync");gs.add_argument("--share",action="store_true");gs.add_argument("--profile",default="mem-git")
    sc=sub.add_parser("scope-conflicts");sc.add_argument("paths",nargs="+");sc.add_argument("--exclude-id")
    s=sub.add_parser("search");s.add_argument("query")
    o=sub.add_parser("decision");o.add_argument("text");o.add_argument("--share",action="store_true");o.add_argument("--profile",required=True);o.add_argument("--key",required=True)
    cr=sub.add_parser("create");cr.add_argument("summary");cr.add_argument("--profile",required=True);cr.add_argument("--key",required=True);cr.add_argument("--path",action="append",default=[]);cr.add_argument("--needs",action="append",default=[])
    for a in ("claim","renew","release","complete","fail","block","reply"):
        c=sub.add_parser(a);c.add_argument("id");c.add_argument("--profile",required=True)
        if a in ("complete","fail","block","reply"):c.add_argument("summary")
        if a=="reply":c.add_argument("--key",required=True)
    a=p.parse_args()
    if a.cmd=="decisions" and a.action=="key":
        decisions.save_key(state_root(),sys.stdin.read());print(json.dumps({"saved":True}));return
    project=repo(Path.cwd())
    if not project:raise ValueError("Run inside a Git checkout")
    if a.cmd=="init":
        c=validate_config({k:v for k,v in vars(a).items() if k!="cmd" and v is not None})
        identity=Board(c).identity()
        install_config(project,c)
        print(json.dumps({"configured":True,"board":identity.get("board"),"channel":c["channel"]}));return
    c=read_config(project)
    if not c:raise ValueError("Run mem init first; no Board calls made")
    if a.cmd=="decisions":
        install_config(project,{**c,"decisions":a.action=="on"})
        print(json.dumps({"decisions":a.action=="on","key":bool(decisions.load_key(state_root()))}));return
    b=Board(c)
    if a.cmd=="status":
        with connect(project) as db:
            out={"local_memory":db.execute("SELECT count(*) FROM memory").fetchone()[0],"last_capture":db.execute("SELECT max(created) FROM receipts WHERE event='UserPromptSubmit'").fetchone()[0],"decisions":bool(c.get("decisions")),"last_relevance":(db.execute("SELECT relevance FROM receipts WHERE relevance IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone() or [None])[0],"git":snapshot(Path.cwd(),c.get("base","main"))}
        print(json.dumps(out))
    elif a.cmd=="git-sync":print(json.dumps(sync_git(project,c,a.share,a.profile)))
    elif a.cmd=="search":
        with connect(project) as db:print(json.dumps(retrieve(db,a.query),ensure_ascii=False))
    elif a.cmd=="decision":
        with connect(project) as db:remember(db,"explicit-owner-cli",a.key,a.text,"explicit_decision")
        if a.share:print(json.dumps(b.post_decision(a.text,a.profile,a.key)))
        else:print(json.dumps({"saved":True,"shared":False}))
    elif a.cmd=="tasks":print(json.dumps(b.tasks(),ensure_ascii=False))
    elif a.cmd=="scope-conflicts":print(json.dumps(b.scope_conflicts(a.paths,a.exclude_id)))
    else:
        try:write(b,a)
        finally:b.forget_cache(project)
def write(b,a):
    if a.cmd=="create":print(json.dumps({"id":b.create(a.summary,a.profile,a.key,a.path,a.needs)}))
    elif a.cmd=="reply":print(json.dumps(b.reply(a.id,a.summary,a.profile,a.key)))
    else:print(json.dumps(b.transition(a.cmd,a.id,a.profile,getattr(a,"summary",None))))
if __name__=="__main__":
    try:main()
    except (BoardError,ValueError) as e:print("Mem: "+str(e),file=sys.stderr);sys.exit(1)
