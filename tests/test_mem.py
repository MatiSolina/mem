import json,os,pathlib,subprocess,sys,tempfile,unittest
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"plugins/mem/hooks"))
import core,hook,decisions
class MemTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patch=patch.dict(os.environ,{"MEM_STATE_DIR":self.tmp.name})
        self.patch.start();self.addCleanup(self.patch.stop)
        self.root=pathlib.Path(self.tmp.name)/"repo";self.root.mkdir()
        subprocess.run(["git","init","-q",str(self.root)],check=True)
        self.project=core.repo(self.root)
        self.conf={"url":"http://127.0.0.1:15454/api/board","channel":"mem/test","base":"main"}
    def test_unconfigured_is_silent(self):
        with patch.object(core.Board,"command",side_effect=AssertionError("unexpected network")):
            self.assertEqual(hook.run({"hook_event_name":"UserPromptSubmit","cwd":str(self.root),"session_id":"s","prompt":"hello"}),{})
    def test_repo_isolation(self):
        other=pathlib.Path(self.tmp.name)/"other";other.mkdir();subprocess.run(["git","init","-q",str(other)],check=True)
        self.assertNotEqual(core.repo(other)["key"],self.project["key"])
    def test_url_scope(self):
        for url in ("http://example.org/path","https://user:pass@example.org/path","https://example.org/path?token=a"):
            with self.assertRaises(ValueError):core.validate_config({**self.conf,"url":url})
        with self.assertRaises(ValueError):core.validate_config({"channel":"mem/test","scope":"team"})
    def test_memory_dedup_and_relevance(self):
        with core.connect(self.project) as db:
            self.assertTrue(core.remember(db,"s","1","Prefer caching product queries."))
            self.assertFalse(core.remember(db,"s","1","Prefer caching product queries."))
            core.remember(db,"s2","2","Make the sidebar violet.")
            self.assertEqual(len(core.retrieve(db,"product queries")),1)
    def test_redaction(self):
        self.assertNotIn("ghp_123456",core.clean("ghp_123456"))
        self.assertNotIn("owner@example.com",core.clean("owner@example.com"))
    def test_git_archive_baseline_and_delta(self):
        remote=pathlib.Path(self.tmp.name)/"remote.git"
        subprocess.run(["git","init","--bare","-q",str(remote)],check=True)
        def g(*args):
            return subprocess.run(["git","-C",str(self.root),*args],check=True,capture_output=True,text=True)
        g("config","user.email","fixture@example.invalid");g("config","user.name","Fixture")
        g("checkout","-b","main")
        (self.root/"README.md").write_text("fixture");g("add","README.md");g("commit","-m","initial")
        g("remote","add","origin",str(remote));g("push","-u","origin","main")
        self.assertEqual(core.sync_git(self.project,self.conf)["new"],1)
        self.assertEqual(core.sync_git(self.project,self.conf)["new"],0)
        (self.root/"README.md").write_text("fixture 2");g("add","README.md");g("commit","-m","next");g("push","origin","main")
        self.assertEqual(core.sync_git(self.project,self.conf)["new"],1)
        with patch.object(core.Board,"post_commit",return_value={}) as m:
            self.assertEqual(core.sync_git(self.project,self.conf,True)["shared"],2)
            self.assertEqual(core.sync_git(self.project,self.conf,True)["shared"],0)
            self.assertEqual(m.call_count,2)
    def test_claude_task_notification_is_not_user_memory(self):
        # Claude Code delivers background-task results through UserPromptSubmit.
        core.install_config(self.project,self.conf)
        with patch.object(core.Board,"command",side_effect=AssertionError("unexpected Board read")):
            self.assertEqual(hook.run({"hook_event_name":"UserPromptSubmit","cwd":str(self.root),"session_id":"s","prompt":"<task-notification>\n<task-id>x</task-id>\n<result>agent output</result>"}),{})
        with core.connect(self.project) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memory").fetchone()[0],0)
    def test_distinct_board_namespaces(self):
        self.assertNotEqual(core.board_namespace(self.conf),core.board_namespace({**self.conf,"channel":"different"}))
    def test_no_cross_channel(self):
        b=core.Board(self.conf)
        with patch.object(b,"command",return_value={"message":{"channel":"other"}}):
            with self.assertRaises(core.BoardError):b.transition("claim","2","worker")
    def test_board_error_reason_survives_cli_hint_line(self):
        error='{"status":"error","reason":"task_claimed"}\n'
        for stderr in (error,'<claude-code-hint v="1" />\n'+error):
            with patch.object(core.subprocess,"run",return_value=subprocess.CompletedProcess([],1,"",stderr)):
                with self.assertRaisesRegex(core.BoardError,"^task_claimed$"):core.Board(self.conf).command("whoami")
    def test_board_unavailable_warning(self):
        core.install_config(self.project,self.conf)
        with patch.object(core.Board,"recent",side_effect=core.BoardError("timeout")):
            r=hook.run({"hook_event_name":"UserPromptSubmit","cwd":str(self.root),"session_id":"s","turn_id":"1","prompt":"Use cached queries"})
        self.assertIn("coordination is unverified",r["hookSpecificOutput"]["additionalContext"])
    def test_known_worker_prompt_not_captured(self):
        import uuid
        sid=str(uuid.uuid4())
        home=pathlib.Path(self.tmp.name)/"codex";sessions=home/"sessions";sessions.mkdir(parents=True)
        transcript=sessions/("rollout-fixture-"+sid+".jsonl")
        transcript.write_text(json.dumps({"type":"session_meta","payload":{"id":sid,"thread_source":"agent_created_thread","source":"vscode"}})+"\n")
        core.install_config(self.project,self.conf)
        with patch.dict(os.environ,{"CODEX_HOME":str(home)}),patch.object(core.Board,"command",side_effect=AssertionError("unexpected Board read")):
            self.assertEqual(hook.run({"hook_event_name":"UserPromptSubmit","cwd":str(self.root),"session_id":sid,"transcript_path":str(transcript),"prompt":"agent generated instructions"}),{})
    def test_no_raw_prompt_auto_share(self):
        core.install_config(self.project,{**self.conf,"auto_task":True})
        with patch.object(core.Board,"recent",return_value=[]),patch.object(core.Board,"create",return_value="7") as m:
            a={"hook_event_name":"UserPromptSubmit","cwd":str(self.root),"session_id":"s","turn_id":"1","prompt":"Private strategy"}
            hook.run(a);hook.run(a)
            self.assertEqual(m.call_count,1);self.assertNotIn("Private strategy",str(m.call_args))
    def test_stop_never_completes_task(self):
        core.install_config(self.project,self.conf)
        with patch.object(core.Board,"command",side_effect=AssertionError("unexpected Board write")):
            self.assertEqual(hook.run({"hook_event_name":"Stop","cwd":str(self.root),"session_id":"s"}),{})
    def test_board_context_is_bounded(self):
        b=core.Board(self.conf)
        root={"id":"7","channel":"mem/test","text":"Improve inventory indexing","task":{"state":"claimed"},"author":{"handle":"worker"}}
        with patch.object(b,"command",return_value={"threads":[{"message":root},{"message":{**root,"channel":"other","id":"8"}}]}):
            self.assertEqual([r["thread"] for r in b.context("inventory")],["7"])
    def prompt(self,text,sid="s",**extra):
        r=hook.run({"hook_event_name":"UserPromptSubmit","cwd":str(self.root),"session_id":sid,"prompt":text,**extra})
        return r.get("hookSpecificOutput",{}).get("additionalContext","")
    def test_coordination_survives_long_history(self):
        core.install_config(self.project,self.conf)
        with core.connect(self.project) as db:
            for i in range(8):core.remember(db,"old"+str(i),"1","checkout totals rounding note "+str(i)+" "+("detail"+str(i)+" ")*140)
        held={"thread":"7","state":"claimed","holder":core.session_profile("s"),"until":"later","summary":"Unrelated held work","author":"a"}
        open_={"thread":"8","state":"ready","summary":"Refactor checkout totals","author":"a"}
        with patch.object(core.Board,"recent",return_value=[held,open_]):ctx=self.prompt("fix checkout totals rounding")
        self.assertIn("Tasks you hold",ctx);self.assertIn('"8"',ctx);self.assertIn("Prior user-role",ctx)
        self.assertLessEqual(len(ctx),hook.LIMIT)
        for line in ctx.splitlines():
            if line.startswith("["):json.loads(line)  # never cut mid-item
    def test_current_session_is_not_repeated(self):
        core.install_config(self.project,self.conf)
        with patch.object(core.Board,"recent",return_value=[]):
            self.prompt("Always round checkout totals half up");self.assertNotIn("half up",self.prompt("fix checkout totals"))
            self.assertIn("half up",self.prompt("fix checkout totals",sid="other"))
            r=hook.run({"hook_event_name":"SessionStart","source":"compact","cwd":str(self.root),"session_id":"s"})
            self.assertIn("half up",r["hookSpecificOutput"]["additionalContext"])
    def test_word_variants_match_and_decisions_rank_first(self):
        with core.connect(self.project) as db:
            core.remember(db,"a","1","No usemos caché para los precios, invalida mal")
            core.remember(db,"b","1","run the precio cache script again and show output of precio cache")
            core.remember(db,"c","1","Implement inventory-related queries")
            top=core.retrieve(db,"cache de precio",strict=True)
            self.assertIn("No usemos",top[0]["text"])
            self.assertEqual(len(core.retrieve(db,"inventory query",strict=True)),1)
            self.assertEqual(core.retrieve(db,"ok dale, please continue",strict=True),[])
    def test_index_picks_up_rows_from_older_versions(self):
        with core.connect(self.project) as db:
            core.retrieve(db,"anything")
            db.execute("INSERT INTO memory VALUES('x','old','1','user_prompt','Webhook retries stop after five attempts',1.0)")
            self.assertEqual(len(core.retrieve(db,"webhook retry",strict=True)),1)
    def test_settled_tasks_rank_below_open_ones(self):
        b=core.Board(self.conf);t=lambda i,s:{"thread":i,"state":s,"summary":"Inventory cache invalidation"}
        self.assertEqual([x["thread"] for x in b.select("inventory cache",[t("1","completed"),t("2","ready")])],["2","1"])
    def test_board_cache_outage_and_invalidation(self):
        b=core.Board(self.conf);t=[{"thread":"1","state":"ready","summary":"x"}]
        with core.connect(self.project) as db:
            with patch.object(b,"recent",return_value=t) as m:
                b.cached_recent(db);self.assertEqual(b.cached_recent(db)[0],t);self.assertEqual(m.call_count,1)
            db.execute("UPDATE board_cache SET fetched=fetched-60,read=read-60")
            with patch.object(b,"recent",side_effect=core.BoardError("TimeoutExpired")) as m:
                threads,age,error=b.cached_recent(db);self.assertEqual((threads,error),(t,"TimeoutExpired"));self.assertGreater(age,50)
                self.assertEqual(b.cached_recent(db)[2],"TimeoutExpired");self.assertEqual(m.call_count,1)
        b.forget_cache(self.project)
        with core.connect(self.project) as db:self.assertIsNone(db.execute("SELECT 1 FROM board_cache").fetchone())
    def test_identity_guard(self):
        core.install_config(self.project,self.conf)
        def use(profile,tool="mcp__plugin_mem_mem__claim_task",**extra):
            return hook.run({"hook_event_name":"PreToolUse","cwd":str(self.root),"session_id":"s","tool_name":tool,"tool_input":{"id":"1","profile":profile},**extra})
        mine=core.session_profile("s");child=core.session_profile("s","agent-1")
        self.assertEqual(use(mine),{});self.assertEqual(use(child,agent_id="agent-1"),{})
        for r in (use("claude-a"),use(core.session_profile("other")),use(mine,agent_id="agent-1"),use(child,agent_id="agent-2"),use(None)):
            self.assertEqual(r["hookSpecificOutput"]["permissionDecision"],"deny")
        self.assertIn(mine,use("claude-a")["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(use("x",tool="mcp__plugin_mem_mem__board_tasks"),{})
    def test_task_label_names_the_client(self):
        self.assertEqual([hook.client(d) for d in ({"turn_id":"1"},{"prompt_id":"1"},{})],["Codex","Claude Code","Agent"])
    def judged(self,answer,prompt="devolver la plata al cliente",on=True,sid="s"):
        core.install_config(self.project,{**self.conf,"decisions":on})
        threads=[{"thread":"8","state":"ready","summary":"Partial refunds endpoint"},{"thread":"9","state":"ready","summary":"Violet sidebar"}]
        with patch.dict(os.environ,{"AI_GATEWAY_API_KEY":"k"*20}),patch.object(core.Board,"recent",return_value=threads),patch.object(decisions,"post",side_effect=answer) as m:
            return self.prompt(prompt,sid=sid),m
    def answer(self,body,key,timeout):
        self.assertTrue(body["providerOptions"]["gateway"]["zeroDataRetention"])
        return {"answers":[{"type":"predicate","probability":.9 if "efund" in q["instructions"] else .1} for q in body["questions"]]}
    def test_decision_api_finds_what_words_cannot(self):
        with core.connect(self.project) as db:
            core.remember(db,"a","1","Refunds must always go through the ledger");core.remember(db,"b","1","We decided the sidebar is violet")
        ctx,m=self.judged(self.answer)
        self.assertIn("ledger",ctx);self.assertIn('"8"',ctx);self.assertNotIn("iolet",ctx);self.assertEqual(m.call_count,1)
    def test_decision_api_is_opt_in(self):
        _,m=self.judged(self.answer,on=False);self.assertEqual(m.call_count,0)
    def test_decision_api_failure_falls_back_and_pauses(self):
        with core.connect(self.project) as db:core.remember(db,"a","1","Checkout totals always round half up")
        ctx,m=self.judged(decisions.DecisionError("http_402"),"fix checkout totals")
        self.assertIn("half up",ctx);self.assertEqual(m.call_count,1)
        ctx,m=self.judged(self.answer,"fix checkout totals again",sid="s2");self.assertIn("half up",ctx);self.assertEqual(m.call_count,0)
    def test_one_decision_api_timeout_does_not_pause(self):
        calls=[self.judged(decisions.DecisionError("timeout"),"fix checkout totals",sid=str(i))[1].call_count for i in range(3)]
        self.assertEqual(calls,[1,1,0])
    def test_decision_api_bad_answers_are_errors(self):
        for bad in ({"answers":[]},{},{"answers":["x"]}):
            with patch.object(decisions,"post",return_value=bad),self.assertRaises(decisions.DecisionError):decisions.judge("p",[("1","memory","t")],"k"*20)
        with patch.object(decisions,"post",return_value={"answers":[{"type":"refusal"}]}):self.assertEqual(decisions.judge("p",[("1","memory","t")],"k"*20),{"1":0})
    def test_hung_decision_request_does_not_hold_the_process(self):
        code="import sys,time;sys.path.insert(0,sys.argv[1]);import decisions\ndecisions.post=lambda *a:time.sleep(20)\ntry:decisions.judge('p',[('1','memory','t')],'k'*20,timeout=.2)\nexcept decisions.DecisionError as e:print(e)"
        r=subprocess.run([sys.executable,"-c",code,str(pathlib.Path(core.__file__).parent)],capture_output=True,text=True,timeout=8)
        self.assertEqual(r.stdout.strip(),"timeout")
    def test_decision_api_sees_the_latest_reply(self):
        core.install_config(self.project,{**self.conf,"decisions":True})
        t=[{"thread":"8","state":"claimed","summary":"Agent session abc","latest_reply":"Working on partial refunds"}]
        with patch.dict(os.environ,{"AI_GATEWAY_API_KEY":"k"*20}),patch.object(core.Board,"recent",return_value=t),patch.object(decisions,"post",side_effect=self.answer):
            self.assertIn("Agent session abc",self.prompt("devolver plata"))
    def test_gateway_key_file_is_private(self):
        with patch.dict(os.environ,{"AI_GATEWAY_API_KEY":""}):
            root=core.state_root();decisions.save_key(root,"k"*30+"\n");self.assertEqual(decisions.load_key(root),"k"*30)
            self.assertEqual((root/"gateway.key").stat().st_mode&0o777,0o600)
    def test_mcp_serves_any_client_from_any_directory(self):
        core.install_config(self.project,self.conf)
        with core.connect(self.project) as db:core.remember(db,"a","1","Refunds go through the ledger")
        server=pathlib.Path(core.__file__).parent/"mcp_server.py"
        calls=[{"id":1,"method":"initialize","params":{"clientInfo":{"name":"any"}}},{"id":2,"method":"tools/list"},{"id":3,"method":"tools/call","params":{"name":"search_memory","arguments":{"query":"refunds"}}}]
        r=subprocess.run([sys.executable,str(server),"--repo",str(self.root)],input="".join(json.dumps({"jsonrpc":"2.0",**c})+"\n" for c in calls),capture_output=True,text=True,cwd="/",timeout=20)
        out=[json.loads(l)["result"] for l in r.stdout.splitlines()]
        self.assertEqual(len(out[1]["tools"]),11);self.assertIn("ledger",out[2]["content"][0]["text"])
    def test_versions_match(self):
        root=pathlib.Path(__file__).resolve().parents[1]/"plugins/mem"
        version=json.loads((root/".codex-plugin/plugin.json").read_text())["version"]
        self.assertEqual(json.loads((root/".claude-plugin/plugin.json").read_text())["version"],version)
        self.assertIn("/mem/"+version+"/hooks",(root/".mcp.json").read_text())
        self.assertIn('"version":"'+version+'"',(root/"hooks/mcp_server.py").read_text())
if __name__=="__main__":unittest.main()
