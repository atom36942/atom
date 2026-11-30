"""static/message.html (/page/message): the chat keeps what a user typed and did not send."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

PAGE = (Path(__file__).resolve().parents[1] / "static" / "message.html").read_text()
SCRIPT = "\n".join(re.findall(r"<script>(.*?)</script>", PAGE, re.S))


def definition(name):
    return re.search(rf"^const {name} = .*?$", SCRIPT, re.M).group(0)


class MessagePageTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed (CI runners have it)")
    def test_drafts_are_kept_per_conversation_newest_last_and_bounded(self):
        stub = "let store = {}; const Page = { read: () => store, save: changes => { store = { ...store, ...changes } } };"
        code = "\n".join([stub, *(definition(name) for name in ("DRAFTS_MAX", "draftsRead", "draftRead", "draftSave")), """
draftSave(31, "for ann"); draftSave(32, "for ben"); draftSave(31, "for ann, again");
const kept = { ann: draftRead(31), ben: draftRead(32), order: draftsRead().map(([id]) => id) };
draftSave(32, "  "); kept.benCleared = draftRead(32);
for (let id = 100; id < 130; id++) draftSave(id, "x");
kept.count = draftsRead().length; kept.oldestGone = draftRead(31);
console.log(JSON.stringify(kept));"""])
        result = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"ann": "for ann, again", "ben": "for ben", "order": [32, 31], "benCleared": "", "count": 20, "oldestGone": ""})

    def test_switching_and_sending_keep_the_draft_right(self):
        select = SCRIPT[SCRIPT.index("function select(user"):SCRIPT.index("const merge = ")]
        self.assertLess(select.index("draftSave(S.peer?.id, $(\"text\").value)"), select.index("S.peer = {"), "the old conversation's text is kept before switching")
        self.assertIn('$("text").value = draftRead(user.id)', select)
        self.assertIn("sendingRestore(sending.splice(0), SENDING_UNSURE)", SCRIPT[SCRIPT.index("socket.onclose"):SCRIPT.index("function pollStart")], "a socket that closes before the row came back puts the text back, saying it may have been sent")
        self.assertIn('else if (data.type === "error") { toast(data.message, true); sendingRestore(sending.splice(0, 1)) }', SCRIPT)
        send = SCRIPT[SCRIPT.index('$("send").onsubmit'):SCRIPT.index('$("text").onkeydown')]
        self.assertLess(send.index("clearTimeout(draftTimer)"), send.index("ws.send("), "a draft save pending from the last keystroke never keeps the sent text")

    @unittest.skipUnless(shutil.which("node"), "node is not installed (CI runners have it)")
    def test_unconfirmed_messages_go_back_after_what_is_typed_with_a_note(self):
        stub = """let store = {}, box = "typed since", toasts = []; const Page = { read: () => store, save: changes => { store = { ...store, ...changes } } };
const S = { peer: { id: 31 } }; const $ = () => ({ get value() { return box }, set value(v) { box = v } }); const textGrow = () => {}; const toast = (m, e) => toasts.push(m);"""
        code = "\n".join([stub, *(definition(name) for name in ("DRAFTS_MAX", "draftsRead", "draftRead", "draftSave", "SENDING_UNSURE")), SCRIPT[SCRIPT.index("const sendingRestore = "):SCRIPT.index("const textGrow = ")], """
sendingRestore([{ peer: 31, description: "first" }, { peer: 31, description: "second" }, { peer: 32, description: "to ben" }], SENDING_UNSURE);
sendingRestore([], SENDING_UNSURE);
console.log(JSON.stringify({ box, ben: draftRead(32), ann: draftRead(31), toasts: toasts.length, unsure: toasts[0].includes("may have been sent") }));"""])
        result = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"box": "typed since\nfirst\nsecond", "ben": "to ben", "ann": "typed since\nfirst\nsecond", "toasts": 1, "unsure": True})
