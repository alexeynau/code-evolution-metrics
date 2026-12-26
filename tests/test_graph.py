"""Tests for static import resolution and propagation cost."""

import unittest
from importlib.util import find_spec
from unittest.mock import patch

from code_evolution_metrics.propagation_cost import (
    ImportRecoveryError,
    NoSnapshotError,
    SyntaxErrorStrategy,
    dependency_matrix,
    import_graph,
    module_index,
    propagation_cost_from_graph,
    reachable,
)


class GraphTests(unittest.TestCase):
    def test_chain_includes_indirect_dependencies_and_diagonal(self):
        graph = import_graph({
            "a.py": b"import b, sys\nimport b",
            "b.py": b"from c import helper",
            "c.py": b"import c",
        })
        self.assertEqual(graph, {"a.py": {"b.py"}, "b.py": {"c.py"}, "c.py": set()})
        self.assertEqual(propagation_cost_from_graph(graph), 6 / 9)
        self.assertEqual(dependency_matrix(graph, transitive=False)[0], bytes([0, 1, 0]))
        self.assertEqual(dependency_matrix(graph, transitive=True)[0], bytes([1, 1, 1]))

    def test_cycle_and_isolated_file(self):
        graph = {"a": {"b"}, "b": {"a"}, "c": set()}
        self.assertEqual(reachable(graph, "b"), {"a", "b"})
        self.assertEqual(propagation_cost_from_graph(graph), 5 / 9)

    def test_shared_descendants_and_cycles_across_blocks(self):
        graph = {
            "a": {"b", "c"},
            "b": {"a", "d"},
            "c": {"e"},
            "d": {"e"},
            "e": {"f"},
            "f": {"e"},
            "g": set(),
        }
        # Both routes from {a, b} reach {e, f}. Count each destination once.
        expected = (6 + 6 + 3 + 3 + 2 + 2 + 1) / 49
        self.assertEqual(propagation_cost_from_graph(graph), expected)
        with patch("code_evolution_metrics._graph._MASK_BITS", 1):
            self.assertEqual(propagation_cost_from_graph(graph), expected)

    def test_all_three_vertex_graphs_match_independent_traversals(self):
        nodes = "abc"
        for bits in range(1 << 9):
            graph = {
                v: {w for j, w in enumerate(nodes) if bits & (1 << (3 * i + j))}
                for i, v in enumerate(nodes)
            }
            expected = sum(len(reachable(graph, v)) for v in nodes)
            self.assertEqual(propagation_cost_from_graph(graph), expected / 9, graph)

    def test_long_chain_uses_no_recursion(self):
        n = 3000
        graph = {str(i): {str(i - 1)} if i else set() for i in range(n)}
        self.assertEqual(propagation_cost_from_graph(graph), (n + 1) / (2 * n))

    def test_shared_sink_and_isolate(self):
        graph = {"a": {"c"}, "b": {"c"}, "c": set(), "d": set()}
        self.assertEqual(propagation_cost_from_graph(graph), 6 / 16)

    def test_empty_graph_has_no_measurement(self):
        with self.assertRaises(NoSnapshotError):
            propagation_cost_from_graph({})

    def test_package_imports_across_scopes(self):
        sources = {
            "src/pkg/__init__.py": b"from . import api",
            "src/pkg/api.py": b"import pkg.helper",
            "src/pkg/helper.py": b"",
        }
        for root in (".", "src", "src/pkg"):
            with self.subTest(root=root):
                graph = import_graph(sources, root)
                self.assertEqual(graph["src/pkg/__init__.py"], {"src/pkg/api.py"})
                self.assertEqual(graph["src/pkg/api.py"], {"src/pkg/helper.py"})

    def test_explicit_source_root_has_no_layout_heuristics(self):
        sources = {
            "src/ns/pkg/__init__.py": b"import ns.pkg.helper",
            "src/ns/pkg/helper.py": b"",
        }
        path = "src/ns/pkg/helper.py"
        self.assertEqual(module_index(sources, "src/ns/pkg")["ns.pkg.helper"], path)
        self.assertEqual(module_index(sources, source_root="src")["ns.pkg.helper"], path)
        self.assertEqual(module_index(sources, source_root=".")["src.ns.pkg.helper"], path)
        self.assertEqual(module_index(sources, source_root="src/ns/pkg")["helper"], path)
        self.assertEqual(import_graph(sources, source_root="src"), import_graph(sources, "src"))
        with self.assertRaisesRegex(ValueError, "outside source_root"):
            import_graph(sources, source_root="lib")
        with self.assertRaisesRegex(ValueError, "either root or source_root"):
            module_index(sources, root="src", source_root=".")

    def test_syntax_errors_propagate_by_default(self):
        with self.assertRaises(SyntaxError) as error:
            import_graph({"broken.py": b"import os\nx ="})
        self.assertEqual(error.exception.filename, "broken.py")
        self.assertEqual(error.exception.lineno, 2)

    def test_explicit_recovery(self):
        sources = {"a.py": b"import b\nx =", "b.py": b""}
        if find_spec("tree_sitter") is None or find_spec("tree_sitter_python") is None:
            with self.assertRaisesRegex(ImportRecoveryError, "recovery"):
                import_graph(sources, on_syntax_error=SyntaxErrorStrategy.RECOVER)
            return

        issues = []
        graph = import_graph(sources, on_syntax_error=SyntaxErrorStrategy.RECOVER, issues=issues)
        self.assertEqual(graph["a.py"], {"b.py"})
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].line, 2)
        self.assertEqual(issues[0].import_lines, (1,))
        with self.assertRaises(ImportRecoveryError):
            import_graph({"broken.py": b"from b import"}, on_syntax_error=SyntaxErrorStrategy.RECOVER)
