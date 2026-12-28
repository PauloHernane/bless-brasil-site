import importlib
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))


class TestIaHub(unittest.TestCase):
    def setUp(self):
        os.environ["BLESS_IA_HUB_TOKEN"] = "token-de-teste"
        os.environ["BLESS_IA_HUB_SCOPES"] = "read,write"
        import ia_hub
        self.mod = importlib.reload(ia_hub)
        self.ctx = {
            "cidade_status": lambda: {
                "online": True, "players": 3, "max": 999,
                "hostname": "Bless Brasil Roleplay", "gamemode": "Season 2"},
            "optiklink_status": lambda: {"estado": "running"},
            "discord_status": lambda: {
                "estado": "parcial", "detalhe": "aguardando token no Render",
                "bot_token_configurado": False},
            "sistemas_extras": {
                "tickets": {"estado": "conectado", "detalhe": "fila ativa"}},
            "executar_acao": lambda acao, alvo, valor, motivo, ator: {
                "ok": True, "acao": acao, "token": "nao-vaza"},
        }

    def tearDown(self):
        os.environ.pop("BLESS_IA_HUB_TOKEN", None)
        os.environ.pop("BLESS_IA_HUB_SCOPES", None)

    def test_autorizacao_e_escopo(self):
        self.assertTrue(self.mod.autorizar("Bearer token-de-teste")[0])
        self.assertEqual(self.mod.autorizar("Bearer errado")[1], 401)
        os.environ["BLESS_IA_HUB_SCOPES"] = "read"
        self.assertEqual(
            self.mod.autorizar("Bearer token-de-teste", "write")[1], 403)

    def test_conecte_status_cada_sistema_sem_segredo(self):
        with patch.object(self.mod, "_http_status", return_value=200), \
                patch.object(self.mod, "_http_json",
                             return_value=(200, {"versionName": "1.1.5",
                                                 "versionCode": 120})):
            dados = self.mod.conectar_todos(self.ctx, forcar=True)
        ids = [s["id"] for s in dados["sistemas"]]
        for esperado in ("cidade", "optiklink", "discord", "site", "github",
                         "apk", "render", "ia_hub", "loja_pix", "tickets"):
            self.assertIn(esperado, ids)
        texto = str(dados)
        self.assertNotIn("token-de-teste", texto)
        cidade = next(s for s in dados["sistemas"] if s["id"] == "cidade")
        self.assertEqual(cidade["estado"], "conectado")

    def test_texto_conecte(self):
        with patch.object(self.mod, "conectar_todos", return_value={
                "resumo": {"conectado": 1, "parcial": 1},
                "sistemas": [
                    {"nome": "Cidade", "estado": "conectado",
                     "detalhe": "online", "acao_necessaria": ""},
                    {"nome": "Discord", "estado": "parcial",
                     "detalhe": "aguardando token",
                     "acao_necessaria": "preencher no Render"}]}):
            texto = self.mod.texto_conecte()
        self.assertIn("/conecte", texto)
        self.assertIn("Cidade", texto)
        self.assertIn("Discord", texto)

    def test_mcp_tools_e_acao_confirmada(self):
        lista = self.mod.tratar_mcp(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, self.ctx)
        nomes = [t["name"] for t in lista["result"]["tools"]]
        self.assertIn("conecte", nomes)
        negado = self.mod.tratar_mcp({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "cidade_acao", "arguments": {
                "acao": "anuncio", "valor": "oi"}}}, self.ctx, True)
        self.assertTrue(negado["result"]["isError"])
        ok = self.mod.tratar_mcp({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "cidade_acao", "arguments": {
                "acao": "anuncio", "valor": "oi", "confirmar": True}}},
            self.ctx, True)
        self.assertFalse(ok["result"]["isError"])
        self.assertNotIn("nao-vaza", str(ok))


if __name__ == "__main__":
    unittest.main()
