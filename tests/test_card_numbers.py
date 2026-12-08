"""Номер на каждой карточке страницы разбора (слово владельца 08.12.2026: «ВСЕГДА НУМЕРОВАТЬ КАРТОЧКИ»).

Настоящие `card()`, `render()`, `reportLines()` и `planRow()` из cards.html на заглушке DOM из test_cards_drafts:
номер — первым в шапке каждой карточки, при любом фильтре и после обновления вопроса тот же; он совпадает с номером
в отчёте «Применить» и в списке перед ним. Node.js, данные синтетические.
"""
import json
import shutil
import unittest

from test_cards_drafts import DOM, HTML
from test_cards_ui_buttons import page

PLAN_SRC = "  const placeReasons" + HTML.split("  const placeReasons", 1)[1].split("  // T257b-2", 1)[0]


@unittest.skipUnless(shutil.which("node"), "для проверки JavaScript нужен Node.js")
class CardNumbers(unittest.TestCase):
    def test_number_on_every_card_and_in_report(self):
        result = page(DOM + r'''
          const st = (s) => ({state: s, ts: "t1", source: "local"});
          man.items = ["c1", "c2", "c3"].map((id, i) => item({id, t: `0:0${i + 1}`}));
          man.answer_states = {c1: st("applied")};
          answers = {c1: {id: "c1", version: man.version, kind: "option", option: 0, ts: "t1", source: "local"}};
          const list = document.getElementById("list");
          const shown = () => list.children.map(c => {
            const head = c.querySelector(".head");
            if (head.children[0].className !== "no") throw Error("номер не первым в шапке: " + head.children[0].className);
            return c.dataset.id + "=" + head.children[0].textContent;
          }).join();
          showAll = false; render();
          if (shown() !== "c2=№2,c3=№3") throw Error("фильтр «без ответа»: " + shown());
          showAll = true; render();
          if (shown() !== "c1=№1,c2=№2,c3=№3") throw Error("все карточки: " + shown());
          man.items = [man.items[0], {...man.items[1], rev: 2}, man.items[2]]; render();
          if (shown() !== "c1=№1,c2=№2,c3=№3") throw Error("после обновления вопроса: " + shown());

          const report = reportLines({outcomes: [{id: "c3", card: 3, outcome: "applied", detail: "уточнение"}]}, man.items).join("\n");
          if (!report.includes("(карточки 3)") || !report.includes("Карточка 3 (0:03): уточнение")) throw Error(report);

          const {planRow} = eval("(() => {" + ''' + json.dumps(PLAN_SRC) + r''' + "; return {planRow}; })()");
          const row = planRow({id: "c3", group: "change", partners: ["c1"]});
          const text = row.textContent;
          if (row.children[0].children[0].textContent !== "№3") throw Error("номер в списке перед «Применить»: " + text);
          if (!text.includes("Ответы карточек 3 и 1 правят")) throw Error(text);
        ''')
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
