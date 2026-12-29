"""Dois pedidos ao mesmo tempo, sem sorte: o segundo roda inteiro no meio do primeiro.

`interleave(first, second)` faz o pedido `first` e, no instante em que ele vai abrir
a sua escrita (ou, com `at`, logo antes do primeiro SQL que contem aquele texto),
para tudo e roda `second` ate o fim em outra thread, com o seu commit. E a pior
intercalacao possivel de "ler e depois gravar": o que `first` leu antes de abrir a
escrita ficou velho. Quem abre a escrita antes de ler (db.begin_write) le o que
`second` deixou. Nenhuma espera e nenhum sono: o resultado e sempre o mesmo.
"""

import sqlite3
import threading


class Races:
    def __init__(self, app, monkeypatch, headers):
        self.app = app
        self.monkeypatch = monkeypatch
        self.headers = headers

    def send(self, method, path, body=None):
        kwargs = {} if body is None else {"json": body}
        with self.app.test_client() as client:
            return getattr(client, method)(path, headers=self.headers, **kwargs)

    def interleave(self, first, second, at="BEGIN"):
        """`first` e `second` sao (metodo, caminho[, corpo]). Devolve as duas respostas."""
        answers = {}
        here = threading.current_thread()

        def step(conn, sql):
            if "second" in answers or conn.in_transaction or at not in sql:
                return
            answers["second"] = None  # so uma vez, e nunca dentro do proprio `second`
            other = threading.Thread(target=lambda: answers.update(second=self.send(*second)))
            other.start()
            other.join()

        connect = sqlite3.connect

        def watched(*args, **kwargs):
            conn = connect(*args, **kwargs)
            if threading.current_thread() is here:
                conn.set_trace_callback(lambda sql: step(conn, sql))
            return conn

        with self.monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", watched)
            answers["first"] = self.send(*first)
        assert answers.get("second") is not None, f"o segundo pedido nao rodou (nenhum SQL com {at!r})"
        return answers["first"], answers["second"]
