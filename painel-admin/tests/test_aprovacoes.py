#!/usr/bin/env python3
"""Testes locais (sem rede) do modulo aprovacoes.py."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))
os.environ["APROVACOES_DB"] = str(
    Path(tempfile.mkdtemp()) / "aprovacoes-teste.db")
import aprovacoes  # noqa: E402

CARGO_LIDER = "111111111111111111"
CARGO_OUTRO = "222222222222222222"


def assunto_base(**extra):
    dados = dict(
        tipo="recrutamento-org",
        titulo="Entrada de novo membro na Polícia Federal",
        canal_id="1587473196637093964",
        descricao="Candidato BBR-REC-000123 pede entrada na PF apos "
                  "formulario completo e fase 2 em call aprovada.",
        contexto="Organizacao nivel 3, documentos completos, nivel do "
                 "personagem conferido pela staff no protocolo.",
        impacto_aprovar="Lider libera a setagem do cargo de membro; "
                        "candidato entra na org e no canal de membros.",
        impacto_reprovar="Candidato nao entra, recebe o motivo no "
                         "privado e pode tentar de novo depois.",
        solicitante_id="333333333333333333",
        solicitante_nome="CandidatoTeste",
        guild_id="1587470507249508506",
        cargos_decisores=[CARGO_LIDER],
        cargos_nomes="👑 LÍDER POLÍCIA FEDERAL",
        canal_historico_id="1587473013593477263",
    )
    dados.update(extra)
    return aprovacoes.criar_assunto(**dados)


def interacao(custom_id, roles, tipo=3, user_id="444444444444444444",
              motivo=None):
    dados = {"type": tipo,
             "data": {"custom_id": custom_id},
             "member": {"roles": roles,
                        "user": {"id": user_id, "username": "LiderTeste"}},
             "guild_id": "1587470507249508506",
             "channel_id": "1587473196637093964"}
    if motivo is not None:
        dados["data"]["components"] = [{"type": 1, "components": [
            {"type": 4, "custom_id": "motivo", "value": motivo}]}]
    return dados


class FakeRest:
    def __init__(self):
        self.chamadas = []

    def __call__(self, metodo, caminho, corpo=None):
        self.chamadas.append((metodo, caminho, corpo))
        if caminho == "/users/@me/channels":
            return {"id": "999999999999999999"}
        return {"id": "888888888888888888"}


class TestAprovacoes(unittest.TestCase):
    def test_explicacao_obrigatoria(self):
        with self.assertRaises(aprovacoes.ErroAprovacao):
            assunto_base(descricao="curto")
        with self.assertRaises(aprovacoes.ErroAprovacao):
            assunto_base(impacto_aprovar="")
        with self.assertRaises(aprovacoes.ErroAprovacao):
            assunto_base(contexto="")

    def test_payload_explicado_com_botoes(self):
        assunto = assunto_base()
        payload = aprovacoes.payload_mensagem(assunto)
        embed = payload["embeds"][0]
        nomes = [f["name"] for f in embed["fields"]]
        for esperado in ("📋 O que é o assunto", "📍 Relato da situação",
                         "✅ Se APROVAR, acontece isto",
                         "❌ Se NÃO APROVAR, acontece isto",
                         "🎖️ Quem pode decidir", "⏰ Prazo"):
            self.assertIn(esperado, nomes)
        botoes = payload["components"][0]["components"]
        self.assertEqual(
            [b["label"] for b in botoes],
            ["✅ Aprovar", "❌ Não aprovar"])
        self.assertTrue(all(
            b["custom_id"].startswith("bbr_aprovacao_") for b in botoes))
        self.assertFalse(botoes[0]["disabled"])

    def test_sem_cargo_nao_decide(self):
        assunto = assunto_base()
        resposta = aprovacoes.tratar_interacao(interacao(
            f"bbr_aprovacao_aprovar:{assunto['codigo']}", [CARGO_OUTRO]))
        self.assertIn("Só quem tem o cargo", resposta["data"]["content"])
        self.assertEqual(aprovacoes.buscar(assunto["codigo"])["status"],
                         "pendente")

    def test_admin_discord_sem_cargo_nao_decide(self):
        assunto = assunto_base()
        inter = interacao(f"bbr_aprovacao_aprovar:{assunto['codigo']}",
                          [CARGO_OUTRO])
        inter["member"]["permissions"] = str(0x8)
        resposta = aprovacoes.tratar_interacao(inter)
        self.assertIn("Só quem tem o cargo", resposta["data"]["content"])

    def test_aprovar_registra_trava_e_avisa(self):
        assunto = assunto_base()
        rest = FakeRest()
        publicado = aprovacoes.publicar(assunto["codigo"], rest=rest)
        self.assertEqual(publicado["mensagem_id"], "888888888888888888")
        # um clique decide, sem formulario/motivo/codigo
        resposta = aprovacoes.tratar_interacao(interacao(
            f"bbr_aprovacao_aprovar:{assunto['codigo']}", [CARGO_LIDER]),
            rest=rest)
        self.assertEqual(resposta["type"], 4)
        self.assertIn("✅ Aprovado", resposta["data"]["content"])
        decidido = aprovacoes.buscar(assunto["codigo"])
        self.assertEqual(decidido["status"], "aprovado")
        self.assertEqual(decidido["motivo"], "")
        # botoes travados no payload final
        botoes = aprovacoes.payload_mensagem(
            decidido)["components"][0]["components"]
        self.assertTrue(botoes[0]["disabled"])
        self.assertTrue(botoes[1]["disabled"])
        # segunda decisao recusada
        with self.assertRaises(aprovacoes.ErroAprovacao):
            aprovacoes.decidir(assunto["codigo"], False, "1", "Outro")
        resposta2 = aprovacoes.tratar_interacao(interacao(
            f"bbr_aprovacao_reprovar:{assunto['codigo']}", [CARGO_LIDER]))
        self.assertIn("já decidido", resposta2["data"]["content"])
        # historico + avisos (DM solicitante, canal historico, PATCH)
        eventos = [e["evento"] for e in
                   aprovacoes.historico(assunto["codigo"])["historico"]]
        self.assertIn("aprovado", eventos)
        caminhos = [c[1] for c in rest.chamadas]
        self.assertIn("/users/@me/channels", caminhos)
        self.assertTrue(any(c[0] == "PATCH" for c in rest.chamadas))

    def test_reprovar_com_efeito_registrado(self):
        feitos = []
        aprovacoes.registrar_efeito(
            "teste-efeito",
            lambda a: feitos.append(a["codigo"]) or "efeito ok")
        assunto = assunto_base(tipo="teste-efeito")
        rest = FakeRest()
        resposta = aprovacoes.tratar_interacao(interacao(
            f"bbr_aprovacao_reprovar:{assunto['codigo']}",
            [CARGO_LIDER]), rest=rest)
        self.assertIn("❌ Não aprovado", resposta["data"]["content"])
        self.assertEqual(feitos, [assunto["codigo"]])
        self.assertEqual(aprovacoes.buscar(assunto["codigo"])["status"],
                         "reprovado")

    def test_paulo_decide_sem_cargo(self):
        assunto = assunto_base()
        resposta = aprovacoes.tratar_interacao(
            interacao(f"bbr_aprovacao_aprovar:{assunto['codigo']}", [],
                      user_id=aprovacoes.OWNER_ID), rest=FakeRest())
        self.assertEqual(resposta["type"], 4)
        self.assertEqual(aprovacoes.buscar(assunto["codigo"])["status"],
                         "aprovado")

    def test_detalhes_mostra_historico(self):
        assunto = assunto_base()
        resposta = aprovacoes.tratar_interacao(interacao(
            f"bbr_aprovacao_detalhes:{assunto['codigo']}", [CARGO_OUTRO]))
        texto = resposta["data"]["content"]
        self.assertIn("Se aprovar:", texto)
        self.assertIn("Histórico:", texto)

    def test_piloto_idempotente_sem_efeito_real(self):
        rest = FakeRest()
        assunto, criado = aprovacoes.garantir_piloto(rest=rest)
        self.assertTrue(criado)
        self.assertEqual(assunto["tipo"], "piloto_teste")
        self.assertEqual(assunto["canal_id"],
                         aprovacoes.PILOTO_CANAL_ID)
        self.assertEqual(assunto["mensagem_id"], "888888888888888888")
        posts = [c for c in rest.chamadas if c[0] == "POST"]
        self.assertEqual(len(posts), 1)
        botoes = posts[0][2]["components"][0]["components"]
        self.assertEqual(
            [b["label"] for b in botoes],
            ["✅ Aprovar", "❌ Não aprovar"])
        # segunda subida nao posta de novo
        de_novo, criado2 = aprovacoes.garantir_piloto(rest=rest)
        self.assertFalse(criado2)
        self.assertEqual(de_novo["codigo"], assunto["codigo"])
        self.assertEqual(
            len([c for c in rest.chamadas if c[0] == "POST"]), 1)

    def test_outro_sistema_retorna_none(self):
        self.assertIsNone(aprovacoes.tratar_interacao(
            interacao("bbr_recrutamento_aprovar:X", [CARGO_LIDER])))



class TestTesteManutencaoApk(unittest.TestCase):
    def test_teste_apk_marca_paulo_um_clique(self):
        rest = FakeRest()
        assunto, criado = aprovacoes.garantir_teste_manutencao_apk(
            rest=rest)
        self.assertTrue(criado)
        self.assertEqual(assunto["tipo"], "manutencao_apk_teste")
        posts = [c for c in rest.chamadas if c[0] == "POST"]
        self.assertEqual(len(posts), 1)
        payload = posts[0][2]
        self.assertIn(f"<@{aprovacoes.OWNER_ID}>", payload["content"])
        botoes = payload["components"][0]["components"]
        self.assertEqual([b["label"] for b in botoes],
                         ["✅ Aprovar", "❌ Não aprovar"])
        campos = {f["name"]: f["value"]
                  for f in payload["embeds"][0]["fields"]}
        self.assertIn("build de teste",
                      campos["✅ Se APROVAR, acontece isto"])
        self.assertIn("cancela a correção",
                      campos["❌ Se NÃO APROVAR, acontece isto"])
        de_novo, criado2 = aprovacoes.garantir_teste_manutencao_apk(
            rest=rest)
        self.assertFalse(criado2)
        self.assertEqual(de_novo["codigo"], assunto["codigo"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
