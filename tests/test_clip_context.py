"""П2-9: звук карточки по контексту места — запас до и после по причинам места, края по границам слов,
соседние места одной сборки слушаются одним звуком (listen_with) не длиннее MAX_SHARED_CLIP."""
import atexit
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="rt-clipctx-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
if "paths" not in sys.modules:                       # данные программы — во временную папку до любого импорта
    os.environ["RUS_TRANSCRIBER_DATA"] = _TMP
sys.path.insert(0, str(Path(__file__).resolve().parent))

import db_record as DB
import freeform
import review_pack
from test_place_heard import card_page


def _words(start, n, step=0.4, dur=0.3):
    return [{"w": f"слово{k}", "s": round(start + k * step, 2), "e": round(start + k * step + dur, 2)}
            for k in range(n)]


def _data(words, review):
    return {"duration": "00:01:00", "speakers": ["S"],
            "segments": [{"speaker": "S", "start": words[0]["s"], "end": words[-1]["e"], "text": "текст",
                          "words": words}],
            "review": review}


def _place(aid, w, reasons=("conf",)):
    return {"id": aid, "t": w["s"], "t1": w["s"], "t2": w["s"], "speaker": "S", "text": w["w"],
            "reasons": list(reasons)}


def _q(aid):
    return {"id": aid, "question": "Как правильно?", "options": [{"label": "Оставить как есть", "decision": {}}]}


class PlacePads(unittest.TestCase):
    def test_pads_follow_reasons_and_after_is_always_longer(self):
        cases = {("overlap",): review_pack.PAD_OVERLAP, ("conf", "voice"): review_pack.PAD_OVERLAP,
                 ("conf",): review_pack.PAD_CLEAN, ("asr", "conf"): review_pack.PAD_CLEAN,
                 ("missed",): review_pack.PAD_DEFAULT, ("gender",): review_pack.PAD_DEFAULT,
                 (): review_pack.PAD_DEFAULT}
        for reasons, pad in cases.items():
            with self.subTest(reasons):
                self.assertEqual(review_pack.place_pads({"reasons": list(reasons)}), pad)
        # «модели расходятся» и противоречие — не чистая речь, даже с причиной asr
        self.assertEqual(review_pack.place_pads({"reasons": ["asr"], "asr_problem": {"state": "disagreement"}}),
                         review_pack.PAD_DEFAULT)
        self.assertEqual(review_pack.place_pads({"reasons": ["conf"], "contradiction": {"proposals": []}}), review_pack.PAD_DEFAULT)
        for before, after in (review_pack.PAD_CLEAN, review_pack.PAD_DEFAULT, review_pack.PAD_OVERLAP):
            self.assertGreater(after, before)
        self.assertGreater(review_pack.PAD_OVERLAP[0], review_pack.PAD_DEFAULT[0])
        self.assertLess(sum(review_pack.PAD_CLEAN), sum(review_pack.PAD_OVERLAP))

    def test_edges_move_to_word_boundaries_not_further_than_snap_max(self):
        data = {"segments": [{"words": [{"s": 8.6, "e": 9.3}, {"s": 13.0, "e": 13.8}, {"s": 20.0, "e": 23.0}]}]}
        self.assertEqual(review_pack._clip_range(data, 10.0, 10.2, (1.0, 3.0)), (8.6, 13.8))
        # край в длинном слове дальше SNAP_MAX от его границы — остаётся на месте
        self.assertEqual(review_pack._clip_range(data, 22.5, 22.5, (1.0, 3.0)), (21.5, 25.5))
        self.assertEqual(review_pack._clip_range(data, 0.5, 0.5, (1.5, 3.5)), (0.0, 4.0))


class SharedClip(unittest.TestCase):
    def build(self, data, questions, append=None):
        with tempfile.TemporaryDirectory() as tmp:
            jp, _md, _rid = DB.new_record(self, data, Path(tmp), "clipctx")
            calls = {}

            def cut(_src, start, stop, out):
                calls[Path(out).name] = (start, stop)
                Path(out).write_bytes(b"synthetic clip")
                return max(0.0, start)

            with mock.patch.object(review_pack, "cut_clip", side_effect=cut):
                review_pack.build(jp, questions)
                if append:
                    review_pack.append_cards(jp, append)
            items = {it["id"]: it for it in review_pack.manifest(jp)["items"]}
        return items, calls

    def test_places_two_words_apart_share_one_sound(self):
        words = _words(10.0, 60)
        # r1 — слово 0, r2 — слово 3 (между ними два слова), r3 — слово 50, далеко
        review = [_place("r1", words[0]), _place("r2", words[3], ("overlap",)), _place("r3", words[50])]
        items, calls = self.build(_data(words, review), [_q("r1"), _q("r2"), _q("r3")])
        r1, r2, r3 = items["r1"], items["r2"], items["r3"]
        self.assertEqual([w["id"] for w in r1["listen_with"]], ["r2"])
        self.assertEqual([w["id"] for w in r2["listen_with"]], ["r1"])
        self.assertNotIn("listen_with", r3)
        self.assertEqual(len(set(calls.values())), 2, calls)          # r1 и r2 — один отрезок
        start, stop = calls[Path(r1["clip"]).name]
        # общий звук: от запаса r2 до (наложение — 3 с) до запаса r2 после (4 с)
        self.assertEqual((start, stop), (max(0.0, words[3]["s"] - 3.0), words[3]["e"] + 4.0))
        # место каждой карточки и соседа — внутри общего клипа, с одного начала
        self.assertAlmostEqual(r1["clip_t1"], words[0]["s"] - start, places=2)
        self.assertAlmostEqual(r1["listen_with"][0]["t1"], r2["clip_t1"], places=2)
        self.assertAlmostEqual(r2["listen_with"][0]["t1"], r1["clip_t1"], places=2)
        self.assertEqual(r1["pad"], list(review_pack.PAD_CLEAN))
        self.assertEqual(r2["pad"], list(review_pack.PAD_OVERLAP))
        # отпечаток вопроса от общего звука не зависит
        self.assertNotIn("listen_with", review_pack._CARD_FP_FIELDS)

    def test_four_words_apart_are_separate(self):
        words = _words(10.0, 30)
        review = [_place("r1", words[0]), _place("r2", words[5])]
        items, _calls = self.build(_data(words, review), [_q("r1"), _q("r2")])
        self.assertFalse(any("listen_with" in it for it in items.values()))

    def test_long_chain_is_split_and_no_clip_exceeds_the_limit(self):
        words = _words(10.0, 100, step=0.9, dur=0.8)
        review = [_place(f"r{k}", words[k * 2]) for k in range(20)]            # через слово, 1,8 с
        items, calls = self.build(_data(words, review), [_q(f"r{k}") for k in range(20)])
        for start, stop in calls.values():
            self.assertLessEqual(stop - start, review_pack.MAX_SHARED_CLIP + 2 * review_pack.SNAP_MAX)
        groups = {tuple(sorted([aid] + [w["id"] for w in it.get("listen_with") or []])) for aid, it in items.items()}
        self.assertGreater(len(groups), 1)
        self.assertEqual(sum(len(g) for g in groups), 20)                     # каждая карточка ровно в одной группе

    def test_cards_appended_together_share_sound_too(self):
        words = _words(10.0, 80)
        review = [_place("r1", words[70]), _place("r2", words[10]), _place("r3", words[12])]
        items, _calls = self.build(_data(words, review), [_q("r1")], append=[_q("r2"), _q("r3")])
        self.assertEqual([w["id"] for w in items["r2"]["listen_with"]], ["r3"])
        self.assertEqual([w["id"] for w in items["r3"]["listen_with"]], ["r2"])
        self.assertNotIn("listen_with", items["r1"])


class FreeformWindow(unittest.TestCase):
    def test_window_follows_card_pad_and_old_cards_keep_old_window(self):
        words = [{"w": "a", "s": s} for s in (7.4, 7.6, 8.1, 10.0, 13.9, 14.1, 16.4, 16.6)]
        got = lambda pad: [w["s"] for w in freeform.window(words, 10.0, 10.0, pad)]
        self.assertEqual(got([1.0, 3.0]), [8.1, 10.0, 13.9])                 # 10 − 1 − 1 … 10 + 3 + 1
        self.assertEqual(got(None), [7.4, 7.6, 8.1, 10.0])                      # пакеты до П2-9: 3,5 до и 1,5 после
        self.assertEqual(got([3.0, 4.0]), [7.4, 7.6, 8.1, 10.0, 13.9, 14.1])


ITEM = {"rev": 1, "t": "00:00:10", "speaker": "S", "text": "", "reply": "S: начало", "question": "Что здесь?",
        "reasons": ["missed"], "recommended": None,
        "options": [{"label": "Прослушал: слов нет", "decision": {"listened": "silence"}}]}


@unittest.skipUnless(shutil.which("node"), "для проверки JavaScript нужен Node.js")
class Page(unittest.TestCase):
    def test_partner_place_played_in_shared_sound_counts_there(self):
        a = dict(ITEM, id="r1", t1=10.0, t2=10.5, clip="clips/r1.r1.mp3", clip_t1=1.5, clip_t2=2.0,
                 listen_with=[{"id": "r2", "t1": 3.0, "t2": 3.5}])
        b = dict(ITEM, id="r2", t1=11.5, t2=12.0, clip="clips/r2.r1.mp3", clip_t1=3.0, clip_t2=3.5,
                 listen_with=[{"id": "r1", "t1": 1.5, "t2": 2.0}])
        moved = dict(b, id="r3", t1=30.0, t2=30.5)          # место соседа сдвинулось: связь не показывается
        far = dict(a, id="r4", listen_with=[{"id": "r3", "t1": 3.0, "t2": 3.5}])
        body = r'''
const events = [];
api = {voiceMode: null, async event(e) { events.push(e); return {}; }, async answer() { return {}; }};
man = {version: "v1", items: %s, heard_ids: []};
const [A, B, , D] = man.items;
const cA = card(A), cB = card(B), cD = card(D);
document.querySelectorAll = () => [cA, cB];
const text = (c) => (c.querySelector(".listen-with") || {}).textContent || "";
if (!text(cA).startsWith("Слушается вместе с карточкой №2")) throw Error("A: " + text(cA));
if (!text(cB).startsWith("Слушается вместе с карточкой №1")) throw Error("B: " + text(cB));
if (text(cD)) throw Error("сдвинутое место показано соседом: " + text(cD));
const listen = (c) => c.querySelectorAll("button.opt").filter(x => "listen" in x.dataset)[0];
const au = cA.querySelector("audio");
au.played = {length: 1, start: () => 1.4, end: () => 2.1}; au.fire("timeupdate");
if (listen(cA).disabled || !listen(cB).disabled) throw Error("своё место открыло соседа раньше времени");
au.played = {length: 1, start: () => 0, end: () => 4.0}; au.fire("timeupdate");
if (listen(cB).disabled) throw Error("место соседа проиграно, а его кнопка закрыта");
const heard = events.filter(e => e.type === "place_heard").map(e => e.id || e.card || JSON.stringify(e));
if (heard.length !== 2) throw Error("place_heard: " + JSON.stringify(events));
''' % json.dumps([a, b, moved, far], ensure_ascii=False)
        out = card_page(body)
        self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == "__main__":
    unittest.main()
