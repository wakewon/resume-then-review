import contextlib
import http.server
import json
import os
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from urllib.parse import urlsplit, parse_qs
import judge_gateway as g
import watch_run, watch_setup

AN={"stop_reason":"end_turn","content":[{"type":"text","text":"COMPLETE"}]}
OA={"choices":[{"finish_reason":"stop","message":{"content":"COMPLETE"}}]}

class Wire:
    def __init__(self,body,code=200):
        self.body=body if isinstance(body,bytes) else json.dumps(body).encode()
        self.status=code
        self.requests=[]
    def builder(self,*handlers):
        self.handlers=handlers
        return self
    def open(self,req,timeout):
        self.requests.append((req,timeout))
        return self
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def read(self,n): return self.body[:n]

class GatewayTests(unittest.TestCase):
    def test_thinking_haiku_and_output_limit(self):
        thought = {"type": "thinking", "thinking": "private"}
        truncated = {"stop_reason": "max_tokens", "content": [thought], "usage": {"output_tokens": 96}}
        cfg = g.configure("claude-haiku-5-5", base="https://g.invalid/v1", auth="bearer")
        env = {"WATCH_GATEWAY_API_KEY": "fixture"}
        wire = Wire(truncated)
        with self.assertRaisesRegex(g.GatewayError, "--judge-max-tokens"):
            g.classify(cfg, g.SMOKE, env, wire.builder)
        self.assertEqual(len(wire.requests), 1)
        self.assertEqual(json.loads(wire.requests[0][0].data)["max_tokens"], 1024)
        for kind in ("thinking", "redacted_thinking"):
            for label in ("COMPLETE", "PARTIAL", "UNKNOWN"):
                parts = [{"type": kind}, {"type": "text", "text": label}]
                self.assertEqual(g.classify(cfg, g.SMOKE, env, Wire(AN | {"content": parts}).builder), label)
        for parts in ([thought], [AN["content"][0]] * 2, [{"type":"tool_use"}, *AN["content"]],
                      [*AN["content"], thought], [None], [{"type":"text","text":"COMPLETE plus more"}]):
            with self.assertRaises(g.GatewayError):
                g.classify(cfg, g.SMOKE, env, Wire(AN | {"content": parts}).builder)
        for value in (0, 15, 4097, "1024", True):
            with self.assertRaises(g.GatewayError):
                g.configure("m", max_tokens=value)
        wire = Wire(AN)
        g.classify(g.configure("m", max_tokens=2048), g.SMOKE, {"WATCH_HAIKU_API_KEY": "fixture"}, wire.builder)
        self.assertEqual(json.loads(wire.requests[0][0].data)["max_tokens"], 2048)

    def test_official_credentials_bound_to_services(self):
        for provider, wrong in (("openai","WATCH_HAIKU_API_KEY"), ("anthropic","WATCH_OPENAI_API_KEY"),
                                ("openai","WATCH_GATEWAY_API_KEY"), ("anthropic","WATCH_GATEWAY_API_KEY")):
            for args in (dict(key_name=wrong), dict(header_env=["X-Extra="+wrong]), dict(query_env=["sig="+wrong])):
                with self.subTest(provider=provider, args=args), self.assertRaises(g.GatewayError):
                    g.configure("m", provider, **args)

    def test_diagnostics_explain_protocol_without_echoing_data(self):
        for raw, hint in ((b"<html>private</html>", "HTML"), (b"data: private", "stream"),
                          (b"private", "JSON"), (b'{"error":"private"}', "error payload"),
                          (json.dumps(OA).encode(), "Chat Completions"),
                          (b'{"stop_reason":"private"}', "stop_reason")):
            with self.assertRaisesRegex(g.GatewayError, hint) as ctx:
                g.parse_response("anthropic", raw)
            self.assertNotIn("private", str(ctx.exception))
        with self.assertRaisesRegex(g.GatewayError, "Markdown"):
            g.configure("m", base="[https://g.invalid](https://g.invalid)")

    def test_base_rules_and_exact_route(self):
        self.assertEqual(g.configure("org/haiku","anthropic",base="https://g.invalid/anthropic").url,
                         "https://g.invalid/anthropic/v1/messages")
        self.assertEqual(g.configure("m","openai",base="https://g.invalid/openai/v1/").url,
                         "https://g.invalid/openai/v1/chat/completions")
        self.assertEqual(g.configure("m","openai",url="https://g.invalid/special/chat").url,"https://g.invalid/special/chat")
        with self.assertRaises(g.GatewayError): g.configure("m",base="https://g.invalid/v1/messages")
        with self.assertRaises(g.GatewayError): g.configure("m",base="https://g.invalid",url="https://g.invalid/m")

    def test_url_constraints(self):
        for endpoint in ("http://example.org/v1/messages","https://user:pass@g.invalid/m","https://g.invalid/m?key=1",
                         "https://g.invalid/m#secret","https://g.invalid:bad/m","file:///tmp/a",
                         "http://192.168.1.1/m","https://g.invalid/m\r\n"):
            with self.subTest(endpoint=endpoint), self.assertRaises(g.GatewayError):
                g.configure("m",url=endpoint,allow_loopback_http=True)
        with self.assertRaises(g.GatewayError): g.configure("m",url="http://localhost:12345/m")
        self.assertTrue(g.configure("m",url="http://[::1]:12345/m",allow_loopback_http=True).url)

    def test_anthropic_custom_wire(self):
        cfg=g.configure("gw/haiku","anthropic",base="https://g.invalid")
        wire=Wire(AN)
        self.assertEqual(g.classify(cfg,g.SMOKE,{"WATCH_GATEWAY_API_KEY":"toy-key"},wire.builder),"COMPLETE")
        req,timeout=wire.requests[0]
        hdr={k.lower():v for k,v in req.header_items()}
        data=json.loads(req.data)
        self.assertEqual(req.full_url,"https://g.invalid/v1/messages")
        self.assertEqual(hdr["x-api-key"],"toy-key")
        self.assertEqual(hdr["anthropic-version"],"2023-06-01")
        self.assertNotIn("authorization",hdr)
        self.assertEqual(timeout,25)
        self.assertEqual(data["model"],"gw/haiku")
        self.assertEqual(set(json.loads(data["messages"][0]["content"])),{"goal","criteria","response"})
        self.assertEqual(wire.handlers[0].proxies,{})
        self.assertIsNone(wire.handlers[1].redirect_request(None,None,302,"",None,"https://other.invalid"))

    def test_openai_body_and_auth(self):
        cfg=g.configure("vendor/model:alias","openai",base="https://g.invalid/v1",
                        key_name="WATCH_JUDGE_TEAM",token_field="max_tokens")
        wire=Wire(OA)
        self.assertEqual(g.classify(cfg,g.SMOKE,{"WATCH_JUDGE_TEAM":"toy-key"},wire.builder),"COMPLETE")
        req,_=wire.requests[0]
        self.assertEqual(req.get_header("Authorization"),"Bearer toy-key")
        self.assertEqual(req.full_url,"https://g.invalid/v1/chat/completions")
        body=json.loads(req.data)
        self.assertEqual(body["max_tokens"],256)
        self.assertNotIn("max_completion_tokens",body)
        self.assertFalse(body["stream"])
        self.assertEqual([x["role"] for x in body["messages"]],["system","user"])
        self.assertEqual(g.configure("m","openai").token_field,"max_completion_tokens")

    def test_legacy_default_and_gateway_key_isolation(self):
        self.assertEqual(g.configure("m").url,"https://api.anthropic.com/v1/messages")
        self.assertEqual(g.configure("m").key_name,"WATCH_HAIKU_API_KEY")
        self.assertEqual(g.configure("m","openai").key_name,"WATCH_OPENAI_API_KEY")
        with self.assertRaises(g.GatewayError): g.configure("m",base="https://g.invalid",key_name="WATCH_HAIKU_API_KEY")
        with self.assertRaises(g.GatewayError): g.configure("m",base="https://g.invalid",key_name="CLAUDE_CODE_OAUTH_TOKEN")
        wire=Wire(AN)
        with self.assertRaises(g.GatewayError):
            g.classify(g.configure("m",base="https://g.invalid"),g.SMOKE,{"WATCH_HAIKU_API_KEY":"must-not-send"},wire.builder)
        self.assertEqual(wire.requests,[])
        with patch.dict(os.environ,{"WATCH_HAIKU_API_KEY":"x","WATCH_GATEWAY_API_KEY":"y",
                                    "WATCH_OPENAI_API_KEY":"z","WATCH_JUDGE_TEAM":"q"}):
            self.assertTrue(g.KEYS.isdisjoint(watch_run.env_for_client()))
            self.assertNotIn("WATCH_JUDGE_TEAM",watch_run.env_for_client())

    def test_auth_override_and_invalid_keys(self):
        cfg=g.configure("m",base="https://g.invalid",auth="bearer")
        wire=Wire(AN)
        g.classify(cfg,g.SMOKE,{"WATCH_GATEWAY_API_KEY":"x"},wire.builder)
        self.assertEqual(wire.requests[0][0].get_header("Authorization"),"Bearer x")
        for secret in ("x\r\nInjected: y","é",""):
            with self.assertRaises(g.GatewayError):
                g.classify(cfg,g.SMOKE,{"WATCH_GATEWAY_API_KEY":secret},wire.builder)
        cfg=g.configure("m","openai",url="https://g.invalid/x",auth="none")
        wire=Wire(OA)
        g.classify(cfg,g.SMOKE,{"WATCH_GATEWAY_API_KEY":"must-not-send"},wire.builder)
        self.assertNotIn("authorization",{k.lower() for k,_ in wire.requests[0][0].header_items()})

    def test_preset_header_is_independent_of_request_protocol(self):
        for name in ("api-key","x-goog-api-key","x-api-key"):
            wire=Wire(OA)
            cfg=g.configure("m","openai",base="https://g.invalid",auth=name)
            g.classify(cfg,g.SMOKE,{"WATCH_GATEWAY_API_KEY":"fixture"},wire.builder)
            headers={k.lower():v for k,v in wire.requests[0][0].header_items()}
            self.assertEqual(headers[name],"fixture")
            self.assertNotIn("authorization",headers)
            self.assertIn("choices",json.loads(wire.body))

    def test_custom_scheme_and_two_environment_headers(self):
        cfg=g.configure("m","openai",base="https://g.invalid",auth="header",
                        custom_header="Authorization",auth_prefix="Token ",
                        header_env=["X-Tenant=WATCH_JUDGE_TENANT","X-App-Secret=WATCH_JUDGE_APP"])
        env={"WATCH_GATEWAY_API_KEY":"fake","WATCH_JUDGE_TENANT":"toy-team","WATCH_JUDGE_APP":"second"}
        wire=Wire(OA)
        g.classify(cfg,g.SMOKE,env,wire.builder)
        hdr={k.lower():v for k,v in wire.requests[0][0].header_items()}
        self.assertEqual(hdr["authorization"],"Token fake")
        self.assertEqual(hdr["x-tenant"],"toy-team")
        self.assertEqual(hdr["x-app-secret"],"second")

    def test_query_default_custom_name_and_encoded_value(self):
        for kw,name in (({},"key"),({"query_key_name":"access_key"},"access_key")):
            cfg=g.configure("m","openai",base="https://g.invalid",auth="query-key",
                            query=["api-version=2025-01-01"],query_env=["sig=WATCH_JUDGE_SIG"],**kw)
            env={"WATCH_GATEWAY_API_KEY":"a+b/c?=","WATCH_JUDGE_SIG":"abc&z=1"}
            wire=Wire(OA)
            g.classify(cfg,g.SMOKE,env,wire.builder)
            u=wire.requests[0][0].full_url
            self.assertEqual(parse_qs(urlsplit(u).query),
                             {"api-version":["2025-01-01"],name:["a+b/c?="],"sig":["abc&z=1"]})
            self.assertNotIn("Authorization",wire.requests[0][0].headers)
            self.assertNotIn("?",cfg.url)

    def test_manual_headers_only_and_missing_or_injected_secret(self):
        cfg=g.configure("m","anthropic",base="https://g.invalid",auth="none",
                        header_env=["Authorization=WATCH_JUDGE_AUTH"])
        wire=Wire(AN)
        g.classify(cfg,g.SMOKE,{"WATCH_JUDGE_AUTH":"Basic dGVzdA=="},wire.builder)
        h={k.lower():v for k,v in wire.requests[0][0].header_items()}
        self.assertEqual(h["authorization"],"Basic dGVzdA==")
        self.assertNotIn("x-api-key",h)
        with self.assertRaises(g.GatewayError): g.classify(cfg,g.SMOKE,{"WATCH_JUDGE_AUTH":"x\r\ny"},wire.builder)
        with self.assertRaises(g.GatewayError): g.classify(cfg,g.SMOKE,{},wire.builder)

    def test_ambiguous_and_reserved_auth_configuration_rejected(self):
        for opts in ({"auth":"header","custom_header":"Host"},
                     {"auth":"header","custom_header":"Proxy-Thing"},
                     {"auth":"header","custom_header":"bad:name"},
                     {"auth":"bearer","header_env":["authorization=WATCH_JUDGE_B"]},
                     {"auth":"query-key","query_env":["KEY=WATCH_JUDGE_B"]},
                     {"auth":"none","query":["api_key=secret"]},
                     {"auth":"none","header_env":["X-Key=WATCH_OPENAI_API_KEY"]},
                     {"auth":"x-api-key","auth_prefix":"Token "},
                     {"auth":"header","custom_header":"X-Key","auth_prefix":"X\ny"},
                     {"auth":"none","query_key_name":"token"}):
            with self.subTest(opts=opts), self.assertRaises(g.GatewayError):
                g.configure("m","openai",base="https://g.invalid",**opts)

    def test_malformed_or_incomplete_response(self):
        invalid=[b"not json",b"x"*(g.MAX_RESPONSE+1),{"choices":[]},
                 {"choices":[{"finish_reason":"length","message":{"content":"COMPLETE"}}]},
                 {"choices":[{"finish_reason":"stop","message":{"content":"COMPLETE","tool_calls":[{}]}}]},
                 {"choices":[{"finish_reason":"stop","message":{"content":"Looks COMPLETE to me"}}]}]
        cfg=g.configure("m","openai",base="https://g.invalid",auth="none")
        for body in invalid:
            with self.subTest(body=str(body)[:100]), self.assertRaises(g.GatewayError):
                g.classify(cfg,g.SMOKE,{},Wire(body).builder)
        for label in ("PARTIAL","UNKNOWN"):
            wire=Wire({"choices":[{"finish_reason":"stop","message":{"content":label}}]})
            self.assertEqual(g.classify(cfg,g.SMOKE,{},wire.builder),label)

    def test_429_and_connection_do_not_retry_or_log_body(self):
        cfg=g.configure("m",url="https://g.invalid/limit",auth="none")
        class Fail(Wire):
            def open(self,req,timeout):
                self.requests.append(req)
                raise urllib.error.HTTPError(req.full_url,429,"response-with-sensitive-text",{},None)
        w=Fail({})
        with self.assertRaisesRegex(g.GatewayError,"429; no retry"):
            g.classify(cfg,g.SMOKE,{},w.builder)
        self.assertEqual(len(w.requests),1)

@contextlib.contextmanager
def local(test):
    seen=[]
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            b=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path,dict(self.headers),b))
            if urlsplit(self.path).path=="/redirect":
                self.send_response(307)
                self.send_header("Location","/received-sensitive")
                self.end_headers()
                return
            result=AN if self.path.endswith("/messages") else OA
            data=json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def log_message(self,*_): pass
    try: server=http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
    except OSError as ex:
        test.skipTest("loopback listener unavailable in this environment: "+type(ex).__name__)
    with server:
        t=threading.Thread(target=server.serve_forever,daemon=True)
        t.start()
        try: yield f"http://127.0.0.1:{server.server_port}",seen
        finally: server.shutdown(); t.join()

class LocalGatewayTests(unittest.TestCase):
    def test_cli_both_protocols_with_actual_loopback_http(self):
        with local(self) as (base,seen):
            for provider in ("anthropic","openai"):
                p=subprocess.run([sys.executable,str(watch_setup.TOOL),"judge-check","--judge-model","toy",
                                  "--judge-provider",provider,"--judge-base-url",base,
                                  "--judge-auth","none","--allow-loopback-http"],
                                 text=True,capture_output=True,timeout=10,check=True)
                self.assertEqual(json.loads(p.stdout),{"provider":provider,"fixture":True,"label":"COMPLETE"})
            self.assertEqual([r[0] for r in seen],["/v1/messages","/v1/chat/completions"])

    def test_loopback_custom_header_and_query_secret_over_real_http(self):
        with local(self) as (base,seen):
            p=subprocess.run([sys.executable,str(watch_setup.TOOL),"judge-check","--judge-model","toy",
                              "--judge-provider","openai","--judge-url",base+"/tenant/chat",
                              "--judge-auth","header","--judge-auth-header","X-Gateway",
                              "--judge-auth-prefix","Token ","--judge-query-env","sig=WATCH_JUDGE_SIG",
                              "--judge-header-env","X-Tenant=WATCH_JUDGE_TENANT","--allow-loopback-http"],
                             env=os.environ|{"WATCH_GATEWAY_API_KEY":"fictional","WATCH_JUDGE_SIG":"x+y/&",
                                             "WATCH_JUDGE_TENANT":"toy"},
                             text=True,capture_output=True,timeout=10,check=True)
            self.assertEqual(json.loads(p.stdout)["label"],"COMPLETE")
            path,headers,_=seen[0]
            self.assertEqual(parse_qs(urlsplit(path).query),{"sig":["x+y/&"]})
            self.assertEqual(headers["X-Gateway"],"Token fictional")
            self.assertEqual(headers["X-Tenant"],"toy")

    def test_query_key_no_forwarding_and_sanitized_diagnostics(self):
        with local(self) as (base,seen):
            cfg=g.configure("m","openai",url=base+"/redirect",auth="query-key",allow_loopback_http=True)
            with self.assertRaises(g.GatewayError) as ctx:
                g.classify(cfg,g.SMOKE,{"WATCH_GATEWAY_API_KEY":"secret-fixture"})
            self.assertEqual(len(seen),1)
            self.assertNotIn("secret-fixture",str(ctx.exception))
            self.assertIn("307",str(ctx.exception))

    def test_actual_redirect_does_not_forward_gateway_key(self):
        with local(self) as (base,seen):
            cfg=g.configure("fixture","openai",url=base+"/redirect",allow_loopback_http=True)
            with self.assertRaisesRegex(g.GatewayError,"307"):
                g.classify(cfg,g.SMOKE,{"WATCH_GATEWAY_API_KEY":"fictional"})
            self.assertEqual([r[0] for r in seen],["/redirect"])

if __name__=="__main__": unittest.main(verbosity=2)
