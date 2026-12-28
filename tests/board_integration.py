"""Exercise the real Vercel Board API, restricted to an explicitly provided loopback board."""
import concurrent.futures,datetime,json,os,pathlib,sys,tempfile,time,uuid
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"plugins/mem/hooks"))
import core,hook
def main():
    url=os.environ["MEM_TEST_BOARD_URL"]
    if not url.startswith("http://127.0.0.1:"):raise RuntimeError("integration tests require a disposable loopback Board")
    with tempfile.TemporaryDirectory() as d:
        os.environ["MEM_STATE_DIR"]=d
        root=pathlib.Path(__file__).resolve().parents[1]
        p=core.repo(root); channel="mem/test-"+uuid.uuid4().hex[:12]
        cfg={"url":url,"channel":channel,"base":"main","auto_task":True}
        b=core.Board(cfg); assert b.identity()["source"]=="vb serve"
        core.install_config(p,cfg)
        a=b.create("Inventory indexing: add a cache for product queries","planner","inventory",["src/inventory.ts"])
        assert b.create("Inventory indexing: add a cache for product queries","planner","inventory",["src/inventory.ts"])==a
        dependent=b.create("Review inventory cache","planner","review",needs=[a])
        assert b.thread(dependent)["message"]["task"]["state"]=="waiting"
        def claim(profile):
            try:b.transition("claim",a,profile);return profile
            except core.BoardError:return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            winners=[v for v in pool.map(claim,["worker-a","worker-b"]) if v]
        assert len(winners)==1,winners
        assert b.scope_conflicts(["src/inventory.ts"])[0]["task"]==a
        assert b.scope_conflicts(["src/inventory.ts"],a)==[]
        winner=winners[0];loser="worker-b" if winner=="worker-a" else "worker-a"
        try:b.transition("complete",a,loser,"should fail");raise AssertionError("unheld claim completed")
        except core.BoardError:pass
        b.transition("renew",a,winner)
        b.reply(a,"Verified inventory cache, synthetic test passed",winner,"progress")
        b.transition("complete",a,winner,"Verified synthetic acceptance")
        assert b.thread(a)["message"]["task"]["state"]=="completed"
        assert b.thread(dependent)["message"]["task"]["state"]=="ready"
        # New native-shaped turns in the actual repo; simulated event inputs, real Board backend.
        e={"hook_event_name":"UserPromptSubmit","cwd":str(root),"session_id":"test-a","turn_id":"one","prompt":"Private user decision: inventory cache should be invalidated on writes"}
        hook.run(e);hook.run(e)
        r=hook.run({**e,"session_id":"test-b","turn_id":"two","prompt":"Review inventory cache"})
        context=r["hookSpecificOutput"]["additionalContext"]
        assert "inventory cache should be invalidated on writes" in context
        assert dependent in context
        with core.connect(p) as db:
            assert db.execute("SELECT count(*) FROM memory").fetchone()[0]==2
            assert db.execute("SELECT count(*) FROM board_sessions").fetchone()[0]==2
        all_tasks=b.tasks(state="all")
        assert len(all_tasks)==4
        assert not any("Private user decision" in t["text"] for t in all_tasks)
        assert all(t.get("noSync") for t in all_tasks)
        # Board success is separate from local claims and completion.
        print("PASS: idempotency, dependency, 2 concurrent claimants/1 winner, wrong-profile completion rejected, renew/reply/complete, dependent ready, cross-session relevance, no raw prompt shared, 4 real Board tasks",flush=True)
        expired=b.create("Synthetic lease expiry control","planner","expiry")
        grant=b.command("tasks","claim",expired,"--lease","30s",profile="stale-worker")
        until=grant["claim"]["until"]
        ends=datetime.datetime.fromisoformat(until.replace("Z","+00:00")).timestamp() if isinstance(until,str) else float(until)
        delay=ends-time.time()+1.5
        assert 0<delay<45, "unexpected lease duration on local fixture"
        print("Waiting for actual Board-granted lease to expire",flush=True)
        time.sleep(delay)
        b.transition("claim",expired,"replacement-worker")
        try:b.transition("complete",expired,"stale-worker","obsolete result");raise AssertionError("stale claim completed")
        except core.BoardError:pass
        b.transition("complete",expired,"replacement-worker","replacement result")
        assert b.thread(expired)["message"]["task"]["result"]=="replacement result"
        print("PASS: real lease expiry, replacement claim, stale completion rejected; only replacement result recorded")
if __name__=="__main__":main()
