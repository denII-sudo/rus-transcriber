"""Аудит страницы карточек 28.11 (Н-А1, Н-А2): исходы сохранения различаются.

Н-А1: запись прошла, а перечитать список не удалось — страница пишет «Сохранено, но список ответов не обновился»,
а не «Не сохранилось»; отказ сервера — по-прежнему «Не сохранилось»; то же для «Применить».
Н-А2: облачная запись — карточка меняется только после успешного `set`; при отказе сообщение видно на карточке,
прежний ответ остаётся; ошибка подписки — предупреждение. Сценарии — по воспроизведению (ops
`research/2026-11-28-audit-na-repro/`). Node-заглушки, данные синтетические.
"""
import pathlib
import shutil
import unittest

from test_cards_ui_buttons import page

PRE = r'''
  man = {version: "v1", items: [{id: "c1", options: [{label: "да"}, {label: "нет"}]}], answer_states: {}};
  answers = {}; live = {};
  const shown = {};
  flash = (id, text) => { shown[id] = text; };
  globalThis.render = () => {};
  const stateEl = {textContent: "", isConnected: true};
  const resp = (status, body) => ({ok: status < 300, status, json: async () => body});
'''


@unittest.skipUnless(shutil.which("node"), "для проверки JavaScript нужен Node.js")
class LocalSave(unittest.TestCase):
    def run_page(self, body):
        result = page(PRE + body)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_saved_but_reload_failed_is_not_a_refusal(self):
        self.run_page(r'''
          global.fetch = async (url) => {
            if (url === "api/answer") return resp(200, {accepted: [{id: "c1", answer: "нет"}]});
            throw new Error("Failed to fetch");                    // перечитывание оборвалось
          };
          api = localApi();
          await send(man.items[0], {option: 1}, stateEl);
          if (shown.c1 !== RELOAD_FAILED) throw Error("показано: " + shown.c1 + " / " + stateEl.textContent);
          if (stateEl.textContent.startsWith("Не сохранилось")) throw Error(stateEl.textContent);
        ''')

    def test_server_refusal_is_still_a_refusal(self):
        self.run_page(r'''
          global.fetch = async () => resp(400, {error: "плохой ответ"});
          api = localApi();
          await send(man.items[0], {option: 1}, stateEl);
          if (stateEl.textContent !== "Не сохранилось: плохой ответ") throw Error(stateEl.textContent);
        ''')

    def test_apply_saved_but_reload_failed_is_marked(self):
        self.run_page(r'''
          global.fetch = async (url) => {
            if (url === "api/apply") return resp(200, {outcomes: []});
            throw new Error("Failed to fetch");
          };
          const rep = await localApi().apply();
          if (!rep.reloadFailed) throw Error(JSON.stringify(rep));
          global.fetch = async () => resp(200, {answers: {}});
          const ok = await localApi().apply();
          if (ok.reloadFailed) throw Error("успех помечен как сбой");
        ''')

    def test_not_stored_with_note_is_not_reported_as_saved(self):
        """К29-2: сервер сказал «не записано» (пропуск не заменяет применённый ответ), а перечитывание не удалось —
        «Сохранено» писать нельзя; причина и просьба обновить страницу — в одном сообщении."""
        self.run_page(r'''
          global.fetch = async (url) => {
            if (url === "api/answer") return resp(200, {accepted: [{id: "c1", kind: "skip", stored: false,
              note: "пропуск не меняет применённый ответ — он остаётся"}]});
            throw new Error("Failed to fetch");
          };
          api = localApi();
          await send(man.items[0], {kind: "skip", text: "пропущено"}, stateEl);
          if (shown.c1 !== "Не записано: пропуск не меняет применённый ответ — он остаётся. "
                           + "Список ответов не обновился — обновите страницу") throw Error("показано: " + shown.c1);
          // без пояснения сервера — общее «ответ не сохранён», тоже не «Сохранено»
          global.fetch = async (url) => {
            if (url === "api/answer") return resp(200, {accepted: [{id: "c1", kind: "skip", stored: false}]});
            throw new Error("Failed to fetch");
          };
          await send(man.items[0], {kind: "skip", text: "пропущено"}, stateEl);
          if (!shown.c1.startsWith("Не записано: ответ не сохранён.")) throw Error("показано: " + shown.c1);
          // записано по-настоящему, а перечитать не удалось — по-прежнему «Сохранено, но…»
          global.fetch = async (url) => {
            if (url === "api/answer") return resp(200, {accepted: [{id: "c1", answer: "нет"}]});
            throw new Error("Failed to fetch");
          };
          await send(man.items[0], {option: 1}, stateEl);
          if (shown.c1 !== RELOAD_FAILED) throw Error("показано: " + shown.c1);
        ''')

    def test_lost_reply_after_commit_is_unknown_not_a_refusal(self):
        """К29-3: ответ самого POST не пришёл (сервер мог записать): не «Не сохранилось: Failed to fetch», а «неизвестно»;
        список с сервера перечитывается и в сообщении так сказано."""
        self.run_page(r'''
          let reads = 0;
          global.fetch = async (url) => {
            if (url === "api/answer") throw new TypeError("Failed to fetch");      // обрыв после записи
            reads++; return resp(200, {answers: {}});
          };
          api = localApi();
          await send(man.items[0], {option: 1}, stateEl);
          if (reads !== 1) throw Error("список не перечитан: " + reads);
          if (shown.c1 !== "Связь с программой оборвалась — неизвестно, сохранился ли ответ. Список ответов обновлён: "
              + "посмотрите, что показано на карточке, и при необходимости ответьте ещё раз.") throw Error("показано: " + shown.c1);
          if (stateEl.textContent.startsWith("Не сохранилось")) throw Error(stateEl.textContent);
          // перечитать тоже не удалось
          global.fetch = async () => { throw new TypeError("Failed to fetch"); };
          await send(man.items[0], {option: 1}, stateEl);
          if (shown.c1 !== "Связь с программой оборвалась — неизвестно, сохранился ли ответ. "
              + "Обновите страницу и посмотрите, что показано на карточке.") throw Error("показано: " + shown.c1);
        ''')

    def test_unreadable_success_reply_is_also_unknown(self):
        """К29-3: сервер ответил 200, но тело не читается — результат тоже неизвестен; а ответ не 2xx не читается — отказ."""
        self.run_page(r'''
          global.fetch = async () => ({ok: true, status: 200, json: async () => { throw new SyntaxError("Unexpected end of JSON input"); }});
          let lost = null;
          try { await localApi().apply(); } catch (e) { lost = e; }
          if (!lost || !lost.lost) throw Error("не помечено как обрыв: " + (lost && lost.message));
          global.fetch = async () => ({ok: false, status: 500, json: async () => { throw new SyntaxError("не JSON"); }});
          let refused = null;
          try { await localApi().apply(); } catch (e) { refused = e; }
          if (!refused || refused.lost || refused.message !== "500") throw Error("отказ принят за обрыв: " + (refused && refused.message));
        ''')

    def test_lost_text_for_apply_and_page_uses_it(self):
        """К29-3: у «Применить» — свои слова; обработчик кнопки различает обрыв и отказ (проверка по тексту страницы)."""
        self.run_page(r'''
          if (lostText(true, true) !== "Связь с программой оборвалась — неизвестно, применились ли ответы. "
              + "Список ответов обновлён: посмотрите состояние карточек.") throw Error(lostText(true, true));
          if (lostText(true, false) !== "Связь с программой оборвалась — неизвестно, применились ли ответы. "
              + "Обновите страницу и посмотрите состояние карточек.") throw Error(lostText(true, false));
        ''')
        html = (pathlib.Path(__file__).resolve().parent.parent / "cards.html").read_text(encoding="utf-8")
        handler = html.split('$("apply").onclick', 1)[1].split("async function start()", 1)[0]
        self.assertIn("e.lost", handler)
        self.assertIn("lostText(true, fresh)", handler)
        self.assertIn('"Не удалось применить: " + e.message', handler)           # отказ сервера — как прежде


@unittest.skipUnless(shutil.which("node"), "для проверки JavaScript нужен Node.js")
class CloudSave(unittest.TestCase):
    CLOUD = r'''
      const notes = [];
      note = (text, kind) => notes.push(text);
      let snapErr = null, setFails = false;
      global.claude = {use: async (what) => what === "db" ? {collection: () => ({
        doc: () => ({set: async () => { if (setFails) throw new Error("синтетический отказ записи"); }}),
        get: async () => ({docs: []}),
        onSnapshot: (ok, err) => { snapErr = err; }})} : null};
    '''

    def run_page(self, body):
        result = page(PRE + self.CLOUD + body)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_write_keeps_previous_answer_and_is_visible(self):
        self.run_page(r'''
          api = await cloudApi();
          live = {c1: {id: "c1", option: 0, ts: "t0", source: "cloud"}}; answers = merge();
          setFails = true;
          stateEl.isConnected = false;                    // карточку перерисовали — прежний элемент снят
          await send(man.items[0], {option: 1}, stateEl);
          if (shown.c1 !== "Не сохранилось: синтетический отказ записи") throw Error("видно: " + shown.c1);
          if (live.c1.option !== 0) throw Error("незаписанный ответ показан как сохранённый: " + JSON.stringify(live.c1));
          setFails = false;
          await send(man.items[0], {option: 1}, stateEl);
          if (live.c1.option !== 1) throw Error("записанный ответ не показан");
        ''')

    def test_subscription_error_warns(self):
        self.run_page(r'''
          api = await cloudApi();
          api.subscribe();
          snapErr(new Error("обрыв"));
          if (!notes.includes(SUBSCRIBE_FAILED)) throw Error(JSON.stringify(notes));
        ''')


if __name__ == "__main__":
    unittest.main()
