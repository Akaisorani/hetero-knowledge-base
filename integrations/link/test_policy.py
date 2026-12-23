"""Negative controls exercise the coordinator boundary without models or sockets."""
import unittest
from unittest.mock import patch
from hub import Problem, search, proposal, publish, answer_evidence

LIBS = {"local":{"id":"local","name":"me","profile":"local"},
        "team":{"id":"team","name":"team","write":True}}


class Policy(unittest.TestCase):
    def test_linked_answers_recheck_library_and_version(self):
        hits = [['linked:["team","same"]', 1], ['linked:["local","same"]', 1]]
        def fake(source, name, args):
            self.assertEqual(name, "get_evidence")
            return dict(object_id="same", file_version=1, excerpt=source["name"])
        with patch("hub.invoke", side_effect=fake):
            self.assertEqual(answer_evidence(LIBS, hits)["texts"], ["team","me"])
            with self.assertRaises(Problem):
                answer_evidence({"local": LIBS["local"]}, hits)
            hits[0][1] = 2
            with self.assertRaises(Problem):
                answer_evidence(LIBS, hits)

    def test_private_data_never_becomes_an_outbound_prompt(self):
        sent=[]
        def fake(source,name,args):
            if source is LIBS["team"]:
                sent.append((name,args))
                text="Fix KBX-441 on Tuesday"
            else:
                text="Private note PRIVATE_SUMMARY_451"
            return {"citations":[dict(object_id="same-id", file_version=1, excerpt=text)]}
        with patch("hub.invoke",side_effect=fake):
            result=search(LIBS,dict(query="Tuesday",scope="documents"))
            self.assertEqual({h["library"] for h in result["citations"]},set(LIBS))
            self.assertEqual(len(sent),1)
            self.assertEqual(sent[0][1]["query"],"Tuesday")
            self.assertNotIn("PRIVATE_SUMMARY",str(sent))
            with self.assertRaises(Problem):
                search(LIBS,dict(query="我叫测试员"))
            self.assertEqual(len(sent),1)

    def test_adaptive_scope_and_explicit_override(self):
        def fake(source,name,args):
            return {"citations":[dict(object_id=str(i), file_version=1, excerpt=t)
                for i,t in enumerate(["Alpha","Alpha","Beta","Gamma","Other"])]}
        with patch("hub.invoke",side_effect=fake):
            def run(q,**args):
                return search({"local":LIBS["local"]},dict(query=q,scope="documents",**args))["citations"]
            self.assertEqual(len(run("Alpha")),1)
            self.assertGreater(len(run("Compare Alpha and Beta versus Gamma")),1)
            self.assertEqual(len(run("Alpha",limit=2)),2)

    def test_publication_rechecks_evidence(self):
        ref=dict(object_id="chunk-001",file_version=1)
        with patch("hub.invoke") as call:
            for text in ["我叫测试员","password=example","电话 13912345678","sample@example.invalid"]:
                call.return_value={"excerpt":text}
                with self.assertRaises(Problem):
                    proposal(LIBS["team"],ref)
            call.return_value={"excerpt":"Approved technical decision"}
            with self.assertRaises(Problem):
                proposal(LIBS["local"],ref)
            with self.assertRaises(Problem):
                proposal(LIBS["team"],dict(ref,object_id="memory:abc"))
            check=proposal(LIBS["team"],ref)
            call.return_value={"excerpt":"Updated technical decision"}
            with self.assertRaises(Problem):
                publish(LIBS["team"],dict(ref,confirmed=check["digest"]))
            self.assertFalse(any(args[0][1]=="apply_knowledge_change" for args in call.call_args_list))


if __name__=="__main__":
    unittest.main()
