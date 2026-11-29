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
        список с сервера перечитывается сразу и ещё раз позже (T277-4); «ответьте ещё раз» не советуем."""
        self.run_page(r'''
          LOST_RECHECK_MS = 0;
          const banner = []; note = (text) => banner.push(text);
          let reads = 0;
          global.fetch = async (url) => {
            if (url === "api/answer") throw new TypeError("Failed to fetch");      // обрыв после записи
            reads++; return resp(200, {answers: {}});
          };
          api = localApi();
          await send(man.items[0], {option: 1}, stateEl);
          const want = "Связь с программой оборвалась — неизвестно, сохранился ли ответ. Список ответов обновлён и обновится "
            + "ещё раз через несколько секунд: посмотрите, что показано на карточке.";
          if (reads !== 1) throw Error("список не перечитан: " + reads);
          if (shown.c1 !== want) throw Error("показано: " + shown.c1);
          if (banner[banner.length - 1] !== want) throw Error("нет сообщения вверху страницы: " + banner);
          if (want.includes("ответьте")) throw Error(want);
          if (stateEl.textContent.startsWith("Не сохранилось")) throw Error(stateEl.textContent);
          await new Promise((done) => setTimeout(done, 30));
          if (reads !== 2) throw Error("повторного перечитывания нет: " + reads);
          // перечитать тоже не удалось
          global.fetch = async () => { throw new TypeError("Failed to fetch"); };
          await send(man.items[0], {option: 1}, stateEl);
          if (shown.c1 !== "Связь с программой оборвалась — неизвестно, сохранился ли ответ. "
              + "Обновите страницу и посмотрите, что показано на карточке.") throw Error("показано: " + shown.c1);
        ''')

    def test_unknown_message_stays_when_card_leaves_the_list(self):
        """T277-1: после перечитывания карточка может стать отвеченной и уйти из «без ответа» — на карточке сообщение
        показать негде (flash её не находит). Оно остаётся вверху страницы и снимается следующим удачным ответом."""
        self.run_page(r'''
          LOST_RECHECK_MS = 0;
          const mode = {textContent: ""};
          document.getElementById = (id) => id === "mode-note" ? mode : null;
          note = (text) => { mode.textContent = text; };
          flash = () => {};                                        // карточки на экране нет
          global.fetch = async (url) => {
            if (url === "api/answer") throw new TypeError("Failed to fetch");
            return resp(200, {answers: {}});
          };
          api = localApi();
          await send(man.items[0], {option: 1}, stateEl);
          if (!mode.textContent.startsWith("Связь с программой оборвалась — неизвестно, сохранился ли ответ.")) throw Error(mode.textContent);
          global.fetch = async (url) => url === "api/answer" ? resp(200, {accepted: [{id: "c1", answer: "нет"}]}) : resp(200, {answers: {}});
          await send(man.items[0], {option: 1}, stateEl);
          if (mode.textContent !== "") throw Error("сообщение не снято: " + mode.textContent);
          mode.textContent = "Другое сообщение страницы";               // чужое сообщение следующий ответ не стирает
          await send(man.items[0], {option: 1}, stateEl);
          if (mode.textContent !== "Другое сообщение страницы") throw Error(mode.textContent);
        ''')

    def test_server_error_is_not_always_a_refusal(self):
        """T277-2: исключение на сервере могло случиться после записи — ошибка без явного отказа это «неизвестно».
        Отказ — только ответ с текстом сервера, без признака unknown и не 5xx; «не 2xx = отказ» тест не закрепляет."""
        self.run_page(r'''
          LOST_RECHECK_MS = 0;
          note = () => {};
          const attempt = async (reply) => {
            global.fetch = async (url) => url === "api/apply" ? reply : resp(200, {answers: {}});
            try { await localApi().apply(); return null; } catch (e) { return e; }
          };
          let e = await attempt(resp(400, {error: "не удалось обработать запрос (код: OSError)", unknown: true}));
          if (!e || !e.lost || e.message !== "Программа ответила ошибкой") throw Error("общая ошибка принята за отказ: " + (e && e.message));
          e = await attempt(resp(500, {error: "что-то"}));
          if (!e || !e.lost) throw Error("5xx принят за отказ");
          e = await attempt({ok: false, status: 400, json: async () => { throw new SyntaxError("не JSON"); }});
          if (!e || !e.lost) throw Error("нечитаемый ответ принят за отказ");
          e = await attempt({ok: true, status: 200, json: async () => { throw new SyntaxError("не JSON"); }});
          if (!e || !e.lost || e.message !== "Связь с программой оборвалась") throw Error("нечитаемый успех: " + (e && e.message));
          e = await attempt(resp(400, {error: "версия пакета изменилась"}));
          if (!e || e.lost || e.message !== "версия пакета изменилась") throw Error("явный отказ принят за неизвестное: " + (e && e.message));
          // на карточке: ошибка сервера — «Программа ответила ошибкой — неизвестно, …», не «Не сохранилось»
          global.fetch = async (url) => url === "api/answer" ? resp(400, {error: "не удалось обработать запрос (код: OSError)", unknown: true})
                                                              : resp(200, {answers: {}});
          api = localApi();
          await send(man.items[0], {option: 1}, stateEl);
          if (!shown.c1.startsWith("Программа ответила ошибкой — неизвестно, сохранился ли ответ.")) throw Error("показано: " + shown.c1);
        ''')

    def test_lost_text_for_apply_and_page_uses_it(self):
        """К29-3: у «Применить» — свои слова; обработчик кнопки различает обрыв и отказ (проверка по тексту страницы)."""
        self.run_page(r'''
          if (lostText(true, true) !== "Связь с программой оборвалась — неизвестно, применились ли ответы. "
              + "Список ответов обновлён и обновится ещё раз через несколько секунд: посмотрите состояние карточек.") throw Error(lostText(true, true));
          if (lostText(true, false, "Программа ответила ошибкой") !== "Программа ответила ошибкой — неизвестно, применились ли ответы. "
              + "Обновите страницу и посмотрите состояние карточек.") throw Error(lostText(true, false));
        ''')
        html = (pathlib.Path(__file__).resolve().parent.parent / "cards.html").read_text(encoding="utf-8")
        handler = html.split('$("apply").onclick', 1)[1].split("async function start()", 1)[0]
        self.assertIn("e.lost", handler)
        self.assertIn("lostText(true, fresh, e.message)", handler)
        self.assertIn('"Не удалось применить: " + e.message', handler)           # явный отказ сервера — как прежде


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
