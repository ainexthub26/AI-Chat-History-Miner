from __future__ import annotations

import copy
import unittest

from history_miner_core.graph import resolve_active_path


class ActivePathTests(unittest.TestCase):
    def test_current_node_parent_chain_defines_active_path(self):
        mapping = {
            "root": {"id": "root", "parent": None, "message": None},
            "u1": {"id": "u1", "parent": "root", "message": {"id": "m1"}},
            "a1": {"id": "a1", "parent": "u1", "message": {"id": "m2"}},
            "u2": {"id": "u2", "parent": "a1", "message": {"id": "m3"}},
            "u2-alt": {"id": "u2-alt", "parent": "a1", "message": {"id": "m4"}},
        }
        original = copy.deepcopy(mapping)

        result = resolve_active_path(mapping, "u2")

        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.active_node_ids, ("root", "u1", "a1", "u2"))
        self.assertNotIn("u2-alt", result.active_node_ids)
        self.assertEqual(mapping, original)

    def test_missing_children_and_null_messages_do_not_break_parent_walk(self):
        mapping = {
            "root": {"id": "root", "parent": None, "message": None},
            "leaf": {"id": "leaf", "parent": "root", "message": None},
        }

        result = resolve_active_path(mapping, "leaf")

        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.active_node_ids, ("root", "leaf"))

    def test_missing_current_node_is_unresolved(self):
        result = resolve_active_path({}, "missing")

        self.assertEqual(result.status, "unresolved")
        self.assertEqual(result.active_node_ids, ())
        self.assertIn("GRAPH_CURRENT_NODE_MISSING", {w.code for w in result.warnings})

    def test_missing_parent_is_unresolved(self):
        mapping = {"leaf": {"id": "leaf", "parent": "missing", "message": None}}

        result = resolve_active_path(mapping, "leaf")

        self.assertEqual(result.status, "unresolved")
        self.assertEqual(result.active_node_ids, ())
        self.assertIn("GRAPH_PARENT_MISSING", {w.code for w in result.warnings})

    def test_parent_cycle_is_unresolved(self):
        mapping = {
            "a": {"id": "a", "parent": "b", "message": None},
            "b": {"id": "b", "parent": "a", "message": None},
        }

        result = resolve_active_path(mapping, "a")

        self.assertEqual(result.status, "unresolved")
        self.assertEqual(result.active_node_ids, ())
        self.assertIn("GRAPH_PARENT_CYCLE", {w.code for w in result.warnings})

    def test_missing_current_node_value_is_unresolved_without_guessing(self):
        mapping = {
            "root": {"id": "root", "parent": None, "message": None},
            "leaf": {"id": "leaf", "parent": "root", "message": None},
        }

        result = resolve_active_path(mapping, None)

        self.assertEqual(result.status, "unresolved")
        self.assertEqual(result.active_node_ids, ())
        self.assertIn("GRAPH_CURRENT_NODE_MISSING", {w.code for w in result.warnings})


if __name__ == "__main__":
    unittest.main()
