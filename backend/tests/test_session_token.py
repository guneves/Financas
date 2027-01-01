"""A sessao (auth.py): so um token assinado aqui, no prazo e de um usuario que existe
abre uma rota; e o banco fora do ar nao e "sessao invalida"."""

import hashlib
import hmac
import importlib
import json
import sqlite3
import time


def auth_module():
    return importlib.import_module("auth")


def signed(header, payload, key=None):
    auth = auth_module()
    parts = [auth.base64url_encode(json.dumps(part).encode()) for part in (header, payload)]
    digest = hmac.new((key or auth.JWT_SECRET).encode(), ".".join(parts).encode(), hashlib.sha256).digest()
    return ".".join([*parts, auth.base64url_encode(digest)])


def me(client, token):
    return client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})


HS256 = {"alg": "HS256", "typ": "JWT"}


def test_only_a_token_signed_here_and_in_time_opens_a_route(client, user):
    payload = {"sub": user["id"], "exp": int(time.time()) + 600}
    assert me(client, signed(HS256, payload)).status_code == 200

    unsigned = signed({"alg": "none"}, payload).rsplit(".", 1)[0]
    bad = {
        "vencido": signed(HS256, {**payload, "exp": int(time.time()) - 60}),
        "sem prazo": signed(HS256, {"sub": user["id"]}),
        "outra chave": signed(HS256, payload, key="dev-secret-change-me"),
        "alg none sem assinatura": f"{unsigned}.",
        "sem a terceira parte": unsigned,
        "usuario que nao existe": signed(HS256, {**payload, "sub": "nao-existe"}),
        "sem usuario": signed(HS256, {"exp": payload["exp"]}),
        "lixo": "é.é.é",
    }
    assert {name: me(client, token).status_code for name, token in bad.items()} == dict.fromkeys(bad, 401)


def test_the_token_of_a_deleted_user_stops_working(client, user, db_module):
    with db_module.get_db() as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (user["id"],))
    assert me(client, user["token"]).status_code == 401


def test_a_database_failure_is_not_an_invalid_session(app_module, client, user, monkeypatch):
    """Um 401 apaga a sessao no navegador e no celular: com o banco ocupado, o dono
    era mandado ao login em todos os aparelhos."""
    def locked(_user_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(auth_module(), "fetch_user_by_id", locked)
    monkeypatch.setitem(app_module.app.config, "PROPAGATE_EXCEPTIONS", False)
    response = client.get("/api/home", headers=user["headers"])
    assert response.status_code == 500
    assert "locked" not in response.get_data(as_text=True)
