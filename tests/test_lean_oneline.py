"""Cross-check the end of an ordinary C++ one-line preview."""
import unittest
from agenthub_orchestration.lean_focus import focus


class OneLinePreview(unittest.TestCase):
    def test_simple_bodies_end_on_definition(self):
        for line in ("void f() {}", "int f(int x) { return x; }"):
            with self.subTest(line=line):
                data={"src/m.cpp":line+"\nvoid other() {\n"+"    work();\n"*50+"}\n"}
                view=focus(dict(inputs=data,tasks=data),"f")
                self.assertEqual(view["snippet"],line)
                self.assertFalse(view["clipped"])

    def test_conservative_multiline(self):
        for head in ("void f() {", "void f() { if (x) { y(); }", 'void f() { puts("}");',
                     "void f() { // }", "void f() { /* } */"):
            with self.subTest(head=head):
                body=head+"\n    more();\n}"
                data={"src/m.cpp":body+"\nvoid g() {}\n"}
                self.assertEqual(focus(dict(inputs=data,tasks=data),"f")["snippet"],body)

    def test_python_single_line_unchanged(self):
        data={"src/m.py":"def one(): return 1\ndef other(): return 2\n"}
        self.assertEqual(focus(dict(inputs=data,tasks=data),"one")["snippet"],"def one(): return 1")
