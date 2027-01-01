#!/usr/bin/env python3
"""Regra permanente do Paulo: relato, ideia, botoes, audio."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))
os.environ.setdefault(
    "APROVACOES_DB",
    str(Path(tempfile.mkdtemp()) / "aprovacoes.db"))

import aprovacoes  # noqa: E402
import regra_paulo  # noqa: E402


class TestRegraPaulo(unittest.TestCase):
    def test_regra_texto_completo(self):
        texto = regra_paulo.REGRA_PERMANENTE
        for trecho in ("Aprovar", "Não aprovar", "Relato da situação",
                       "Ideia de melhoria", "Áudio ou escrito",
                       "Nada executa sem o clique"):
            self.assertIn(trecho, texto)

    def test_exige_aprovacao(self):
        self.assertTrue(regra_paulo.exige_aprovacao(
            "instalar o sistema novo no servidor"))
        self.assertTrue(regra_paulo.exige_aprovacao(
            "publicar a atualização do APK"))
        self.assertFalse(regra_paulo.exige_aprovacao(
            "como está a cidade hoje?"))

    def test_assunto_com_relato_ideia_e_botoes(self):
        postado = {}

        def rest(metodo, caminho, corpo=None):
            postado["corpo"] = corpo
            return {"id": "123456789"}

        assunto = regra_paulo.pedir_aprovacao_paulo(
            titulo="Teste da regra permanente do Paulo",
            situacao="Situação de teste para validar o formato novo "
                     "de aprovação em todos os sistemas.",
            ideia="Usar relato, ideia de melhoria e botões em "
                  "todos os assuntos do Paulo.",
            impacto_aprovar="O formato novo passa a valer em "
                            "todos os sistemas e IAs.",
            impacto_nao_aprovar="Nada muda e o formato é ajustado "
                                "do jeito que o Paulo pedir.",
            rest=rest)
        self.assertEqual(assunto["status"], "pendente")
        corpo = postado["corpo"]
        self.assertIn(f"<@{regra_paulo.OWNER_ID}>", corpo["content"])
        campos = {c["name"]: c["value"]
                  for c in corpo["embeds"][0]["fields"]}
        self.assertIn("📍 Relato da situação", campos)
        self.assertIn("💡 Ideia de melhoria", campos)
        self.assertIn("botões", campos["💡 Ideia de melhoria"])
        botoes = corpo["components"][0]["components"]
        self.assertEqual([b["label"] for b in botoes],
                         ["✅ Aprovar", "❌ Não aprovar"])

    def test_audio_transcrito_e_resposta_curta(self):
        msg = {"content": "",
               "attachments": [{"filename": "audio.ogg",
                                "content_type": "audio/ogg",
                                "url": "https://cdn.discordapp.com/a.ogg"}]}
        texto, veio = regra_paulo.texto_da_mensagem(
            msg, transcrever=lambda url: "instala isso no servidor")
        self.assertTrue(veio)
        self.assertEqual(texto, "instala isso no servidor")
        longa = "Frase um bem clara. " * 60
        curta = regra_paulo.resposta_curta(longa)
        self.assertLessEqual(len(curta), 601)
        self.assertTrue(curta.endswith("."))

    def test_garantir_assunto_regra_idempotente(self):
        chamadas = []

        def rest(metodo, caminho, corpo=None):
            chamadas.append((metodo, caminho))
            return {"id": "987654321"}

        um, novo1 = regra_paulo.garantir_assunto_regra(rest=rest)
        dois, novo2 = regra_paulo.garantir_assunto_regra(rest=rest)
        self.assertEqual(um["codigo"], dois["codigo"])
        self.assertFalse(novo2)


if __name__ == "__main__":
    unittest.main()
