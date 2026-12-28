"""Non-model native installation/inventory check in an isolated CODEX_HOME.
Requires Codex CLI and a disposable local Board. Never edits current user's Codex configuration."""
import json,os,pathlib,select,subprocess,tempfile,time
root=pathlib.Path(__file__).resolve().parents[1]
url=os.environ["MEM_TEST_BOARD_URL"]
if not url.startswith("http://127.0.0.1:"):raise RuntimeError("test requires local fixture Board")
with tempfile.TemporaryDirectory() as d:
    env={**os.environ,"CODEX_HOME":str(pathlib.Path(d)/"codex"),"MEM_STATE_DIR":str(pathlib.Path(d)/"memory")}
    pathlib.Path(env["CODEX_HOME"]).mkdir()
    def cmd(*args):
        return subprocess.run(args,cwd=root,env=env,capture_output=True,text=True,check=True)
    cmd("codex","plugin","marketplace","add",str(root),"--json")
    cmd("codex","plugin","add","mem@mem-local","--json")
    cmd("python3",str(root/"plugins/mem/hooks/mem.py"),"init","--url",url,"--channel","mem/native-fixture")
    p=subprocess.Popen(["codex","app-server","--stdio"],cwd=root,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,bufsize=1)
    def call(id,method,params):
        p.stdin.write(json.dumps({"id":id,"method":method,"params":params})+"\n");p.stdin.flush()
        end=time.monotonic()+20
        while time.monotonic()<end:
            if not select.select([p.stdout],[],[],.5)[0]:continue
            line=p.stdout.readline()
            if not line:break
            v=json.loads(line)
            if v.get("id")==id:return v
        raise TimeoutError(method)
    try:
        call(1,"initialize",{"clientInfo":{"name":"mem-native-fixture","version":"0.1.0"},"capabilities":{"experimentalApi":True}})
        p.stdin.write('{"method":"initialized"}\n');p.stdin.flush()
        r=call(2,"hooks/list",{"cwds":[str(root)]})
        hooks=[x for d in r["result"]["data"] for x in d["hooks"] if x.get("pluginId")=="mem@mem-local"]
        assert len(hooks)==5
        assert all(x.get("trustStatus")=="untrusted" for x in hooks), "test must not bypass native trust"
        t=call(3,"thread/start",{"cwd":str(root),"ephemeral":True})["result"]["thread"]["id"]
        r=call(4,"mcpServerStatus/list",{"serverName":"mem","threadId":t})
        s=r["result"]["data"][0]
        assert len(s["tools"])==11 and not s.get("toolsError"),s.get("toolsError")
        print("PASS: native marketplace installation, 5 untrusted hooks, 11 MCP tools in ephemeral configured thread. No model turn.")
    finally:
        p.terminate()
        try:p.wait(timeout=3)
        except subprocess.TimeoutExpired:p.kill()
