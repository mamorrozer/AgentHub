import unittest
from agenthub_orchestration.lean_edit import parse, instruction
from agenthub_orchestration import lean_transport as http


class EditTests(unittest.TestCase):
    def test_truncated(self):
        with self.assertRaises(http.TransportError) as exc:
            http._decode(b'{"choices":[{"message":{"content":"abc"},"finish_reason":"length"}]}')
        self.assertEqual(exc.exception.code,"truncated")

    def test_sse_cut(self):
        with self.assertRaises(http.TransportError) as exc:
            http._decode(b'data: {"choices":[{"delta":{"content":"partial"}}]}')
        self.assertEqual(exc.exception.code, "truncated")


def block(old, new):
    return f"<<<<<<< SEARCH\n{old}\n=======\n{new}\n>>>>>>> REPLACE\n"


class PatchTests(unittest.TestCase):
    def test_existing_multiblock(self):
        original = "top\r\n  x\r\ny\r\nunchanged\r\nend"
        edit = "Here:\n" + block("end", "last") + block("  x\ny", "  a\nb") + "<<<END>>>"
        self.assertEqual(parse(edit, original)["content"], "top\r\n  a\r\nb\r\nunchanged\r\nlast")

    def test_large_existing(self):
        source = "x\n"*20000 + "marker\n"
        result = parse(block("marker","changed")+"<<<END>>>",source)
        self.assertEqual(result["content"], "x\n"*20000+"changed\n")

    def test_no_unmatched_overlapping_or_synthesized_matches(self):
        for patch in [block("b","a"), block("a","b"), block("","d"),
                      block("c","e")+block("e","f"), block("a\nc","d")+block("c","e")]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                parse(patch + "<<<END>>>", "a\na\nc")

    def test_legacy_only_new(self):
        raw = '{"content":"file"}'
        self.assertEqual(parse(raw,None),{"content":"file"})
        with self.assertRaises(ValueError):
            parse(raw,"existing")

    def test_raw_text(self):
        self.assertIn("SEARCH",instruction("a"))
        self.assertIn("<<<FILE>>>",instruction(None))
        source = r'puts("hello\n");'
        raw = "Here you go:\n<<<FILE>>>\n" + source + "\n<<<END>>>"
        self.assertEqual(parse(raw,None)["content"],source+"\n")

    def test_reject_incomplete(self):
        for raw, old in [(block("a","b"),"a"), ("<<<FILE>>>\nx",None),
                         ("<<<FILE>>>\n"+"x"*http.OUTPUT_BYTES+"\n<<<END>>>",None)]:
            with self.assertRaises(http.TransportError) as exc:
                parse(raw,old)
            self.assertEqual(exc.exception.code,"truncated")

    def test_reject_extra_block(self):
        with self.assertRaises(ValueError):
            parse(block("a","b")+"<<<END>>>\n"+block("c","d"),"a\nc")


class UsageTests(unittest.TestCase):
    def test_decoded(self):
        http._decode(b'{"usage":{"prompt_tokens":125,"completion_tokens":0},"choices":[]}')
        self.assertEqual(http.last_usage(),dict(input_tokens=125, output_tokens=0))
        http.last_usage().clear()
        self.assertTrue(http.last_usage())
        http.reset_usage()
        self.assertEqual(http.last_usage(),{})

    def test_sse_final_chunk(self):
        http._decode(b'data: {"choices":[{"delta":{"content":"a"}}]}\n'
                     b'data: {"usage":{"prompt_tokens":4,"completion_tokens":1}}\n'
                     b'data: [DONE]\n')
        self.assertEqual(http.last_usage(),dict(input_tokens=4,output_tokens=1))

    def test_unknown_or_corrupt(self):
        http._decode(b'{"usage":{"prompt_tokens":1,"completion_tokens":3}}')
        for response in (b'{}', b'{"usage":{"prompt_tokens":-2,"completion_tokens":false}}',
                         b'{"usage":{"prompt_tokens":2.1,"completion_tokens":"4"}}'):
            http._decode(response)
            self.assertEqual(http.last_usage(),{})

    def test_thread_local(self):
        from concurrent.futures import ThreadPoolExecutor
        http._decode(b'{"usage":{"prompt_tokens":8}}')
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.assertEqual(pool.submit(http.last_usage).result(),{})
            pool.submit(http._decode,b'{"usage":{"prompt_tokens":9}}').result()
            self.assertEqual(pool.submit(http.last_usage).result(),dict(input_tokens=9))
        self.assertEqual(http.last_usage(),dict(input_tokens=8))
