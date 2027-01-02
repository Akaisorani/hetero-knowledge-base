"""Controlled interleavings for independent centers. No network or models."""

from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from hub import Hub, Problem, answer_evidence, search


def child(letter):
    return dict(workspace_id="fed-" + letter * 40, name=letter, sync="on",
                status="synced", write=False, updated=1)


class ParallelSearch(unittest.TestCase):
    def test_directory_overlaps_hosts_but_preserves_fallback_order_and_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            hub = Hub(Path(tmp), Path(tmp), "codex")
            for key, host in [("old","a"), ("second","b"), ("new","a"), ("unused","a"),
                              ("personal","a"), ("hidden","c"), ("broken","d")]:
                hub.sources[key] = dict(id=key, host_id=host, center=True, enabled=True,
                                        personal=key=="personal", token=key)
            hub.grants = dict(ids=["old","second","broken","personal"],
                              children={"new":[child("a")["workspace_id"]], "unused":["other"]})
            hub.sources["hidden"]["agent_only"] = "claude"
            entered = threading.Barrier(2, timeout=3)
            calls, events = [], []
            hub.progress = lambda *event: events.append(event)

            def directory(src, op):
                key = src["id"]
                calls.append((key, op))
                if key in ("old","second"):
                    entered.wait()
                if key in ("old","broken"):
                    raise Problem("offline")
                return [child("b")] if key=="second" else [child("a"),child("c")]

            with patch("hub.center_call", side_effect=directory):
                listing = hub.federation()
                self.assertEqual([row["name"] for row in listing.values()], ["b","a"])
                self.assertEqual(listing[child("a")["workspace_id"]]["token"], "new")
                self.assertCountEqual(calls, [(key,"list") for key in ("old","second","new","broken")])
                self.assertLess(calls.index(("old","list")), calls.index(("new","list")))
                self.assertCountEqual(events, [("directory",key) for key,_ in calls])
                hub.federation(manage=True)
                self.assertEqual(hub.unavailable_centers, ["d"])

    def test_four_slow_libraries_cannot_starve_another_host(self):
        sources = {key:dict(name=key, host_id=key[0]) for key in ("a1","a2","a3","a4","a5","b1")}
        ready = threading.Barrier(5, timeout=3)
        first, events = [], []
        def read(src, *args):
            key = src["name"]
            if key == "a5":
                self.assertGreaterEqual(len(first), 5)
            else:
                first.append(key)
                ready.wait()
            return [dict(object_id=key, file_version=1, excerpt="match")], []

        with patch("hub.lookup", side_effect=read):
            result = search(sources, dict(query="match",scope="documents",limit=8),
                            lambda *event: events.append(event))
        self.assertEqual(result["unavailable"], [])
        self.assertEqual([r["library"] for r in result["citations"]], list(sources))
        self.assertCountEqual([key for stage,key in events[:-1] if stage=="done"], list(sources))
        self.assertEqual(events[-1], ("merge",))

    def test_graph_branches_overlap_and_keep_paths_inside_each_center(self):
        sources = {k:dict(name=k, host_id=k[0], center=True, federated=k, status="synced")
                   for k in ("a1","a2","b1","c1")}
        barrier = threading.Barrier(3, timeout=3)
        calls = {}

        def read(src, *args):
            return [dict(object_id="seed-"+src["name"], file_version=1, excerpt="match")], []

        def graph(src, op, args):
            host = src["host_id"]
            calls[host] = op, args
            barrier.wait()
            lib = args["libraries"][-1]
            return [dict(library=lib, object_id="child-"+lib, file_version=1, excerpt="match",
                         retrieval=dict(root_library="a1" if host=="c" else lib, path=[], depth=1))]

        with patch("hub.lookup", side_effect=read), patch("hub.center_call", side_effect=graph):
            result = search(sources, dict(query="match",scope="documents",limit=10))
        for host in ("a","b","c"):
            keys = [k for k in sources if k.startswith(host)]
            self.assertEqual(calls[host], ("traverse",dict(libraries=keys,seeds=[[k,"seed-"+k,1] for k in keys])))
        self.assertEqual(result["warnings"], {"c1":["联邦图谱不可用"]})
        self.assertEqual([r["object_id"] for r in result["citations"]],
                         ["seed-"+k for k in sources] + ["child-a2","child-b1"])

    def test_evidence_overlaps_hosts_but_keeps_repeated_library_positions(self):
        group = {k:dict(host_id=k) for k in ("a","b")}
        hits = [(f'linked:["{key}","r{i}"]', 1) for i,key in enumerate("aaaab")]
        barrier = threading.Barrier(5, timeout=3)
        def evidence(src, ref):
            barrier.wait()
            return dict(ref, excerpt=src["host_id"] + ref["object_id"])
        with patch("hub.evidence", side_effect=evidence):
            self.assertEqual(answer_evidence(group, hits)["texts"], ["ar0","ar1","ar2","ar3","br4"])


if __name__=="__main__":
    unittest.main()
