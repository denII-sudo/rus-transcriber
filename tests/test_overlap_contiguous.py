"""Наложение: непрерывный диапазон отметок и превью результата на карточке.

Сервер (transcript.apply_review): отметки внутри одной реплики расширяются до непрерывного
диапазона от первого до последнего слова, внесённые слова возвращаются в отчёте
`added_between_word_ids`; уже непрерывные отметки и пустой диапазон остаются как были;
отметки через другую реплику по-прежнему отклоняются.
Страница (cards.html): до «Применить» в карточке показаны части реплики с говорящими,
а при несвязных отметках — предупреждение о включённых словах промежутка.
Только синтетика.
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="rt-overlap-cont-data-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
if "paths" not in sys.modules:
    os.environ["RUS_TRANSCRIBER_DATA"] = _TMP
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import transcript  # noqa: E402
from test_overlap_apply import OverlapApplyCase, decision  # noqa: E402


class ContiguousRangeTests(OverlapApplyCase):
    def test_contiguous_marks_change_nothing(self):
        jp, md = self.record()
        data, rep = transcript.apply_review(jp, md, [decision()], by="human")
        self.assertEqual(rep["applied"], 1, rep)
        self.assertNotIn("added_between_word_ids", rep)
        self.assertEqual([(s["speaker"], s["text"]) for s in data["segments"][:3]],
                         [("Анна", "первое предложение говорит"), ("Борис", "И русской водки,"),
                          ("Анна", "а потом конец")])

    def test_gap_inside_segment_extended_and_reported(self):
        jp, md = self.record()
        data, rep = transcript.apply_review(
            jp, md, [decision(word_ids=["w5", "w7"], drop_word_ids=[])], by="human")
        self.assertEqual(rep["applied"], 1, rep)
        self.assertEqual(rep.get("added_between_word_ids"), ["w6"], rep)
        self.assertEqual([s["speaker"] for s in data["segments"][:3]], ["Анна", "Борис", "Анна"])
        self.assertEqual(data["segments"][1]["text"], "И русской водки,")
        [edit] = [e for e in data["edits"] if e["id"] == "r1"]
        self.assertEqual(edit["overlap"]["word_ids"], ["w5", "w6", "w7"])

    def test_gap_through_other_segment_refused(self):
        jp, md = self.record()
        before = transcript.load(jp)
        _data, rep = transcript.apply_review(
            jp, md, [decision(word_ids=["w4", "w11"], drop_word_ids=[])], by="human")
        self.assertEqual(rep["applied"], 0, rep)
        self.assertIn("не в одной реплике", rep["conflicts"][0]["why"])
        after = transcript.load(jp)
        self.assertEqual([(s["speaker"], s["text"]) for s in after["segments"]],
                         [(s["speaker"], s["text"]) for s in before["segments"]])
        self.assertEqual(after["edits"], before["edits"])

    def test_empty_range_keeps_everything(self):
        jp, md = self.record()
        before = transcript.load(jp)
        data, rep = transcript.apply_review(
            jp, md, [{"id": "r1", "overlap": {"word_ids": [], "speaker": "Борис",
                                             "drop_word_ids": []}}], by="human")
        self.assertEqual((rep["applied"], rep["kept"]), (0, 1), rep)
        self.assertNotIn("added_between_word_ids", rep)
        shape = lambda d: [(s["speaker"], s["text"], [w["word_id"] for w in s["words"]]) for s in d["segments"]]
        self.assertEqual(shape(data), shape(before))
        self.assertEqual(data["edits"], before["edits"])


ITEM = {
    "id": "r1", "rev": 1, "t": "00:00:01", "t1": 1.0, "t2": 2.0, "clip": None,
    "speaker": "Анна", "text": "", "reply": "Анна: говорит становится водки. Русской водки, а",
    "question": "Здесь вставка другого говорящего? Отметьте слова вставки и прослушайте фрагмент.",
    "reasons": ["overlap"], "recommended": None, "options": [],
    "overlap_card": {
        "words": [{"word_id": wid, "w": text, "s": 0.0, "e": 0.3} for wid, text in (
            ("w3", "говорит"), ("w4", "становится"), ("w5", "водки."),
            ("w6", "Русской"), ("w7", "водки,"), ("w8", "а"))],
        "segment_speaker": "Анна",
        "preselected_word_ids": ["w4", "w7"],
        "duplicate_word_id": None,
        "speaker_candidates": ["Борис"],
        "speaker": None,
        "zone": {"start": 1.3, "end": 2.3},
    },
}


@unittest.skipUnless(shutil.which("node"), "для проверки JavaScript нужен Node.js")
class PreviewTests(unittest.TestCase):
    def run_page(self, body, item=ITEM):
        from test_place_heard import card_page
        setup = ("const sent = [];\n"
                 "globalThis.render = () => {};\n"
                 "api = {voiceMode: null, async answer(a) { sent.push(a); return {accepted: [{answer: 'ок'}]}; },"
                 " async load() { return {}; }, async event() { return {}; }};\n"
                 "answers = {};\n"
                 "man = {version: 'v1', items: [%s], heard_ids: [], answer_states: {}, card_conditions: {}, conflicts: []};\n"
                 "const it = man.items[0]; const c = card(it);\n"
                 % json.dumps(item, ensure_ascii=False))
        out = card_page(setup + body)
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_gap_preview_merges_parts_and_warns(self):
        self.run_page(r'''
const pv = c.querySelector(".ov-preview"), warn = c.querySelector(".ov-warn");
if (!pv || !pv.textContent.includes("Как будет: Анна: говорит / Борис: становится водки. Русской водки, / Анна: а"))
  throw Error("превью: " + (pv && pv.textContent));
if (!warn || warn.textContent !== "Слова между отметками включены во вставку: водки. Русской")
  throw Error("предупреждение: " + (warn && warn.textContent));
''')

    def test_contiguous_preview_has_no_warning(self):
        item = json.loads(json.dumps(ITEM))
        item["overlap_card"]["preselected_word_ids"] = ["w4", "w5"]
        self.run_page(r'''
const pv = c.querySelector(".ov-preview"), warn = c.querySelector(".ov-warn");
if (!pv || !pv.textContent.includes("Как будет: Анна: говорит / Борис: становится водки. / Анна: Русской водки, а"))
  throw Error("превью: " + (pv && pv.textContent));
if (warn.textContent !== "" || !warn.hidden) throw Error("лишнее предупреждение: " + warn.textContent);
''', item=item)


if __name__ == "__main__":
    unittest.main()
