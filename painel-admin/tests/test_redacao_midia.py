#!/usr/bin/env python3
import os
import sys
import tempfile
import unittest
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="redacao-midia-")
os.environ["PAINEL_STATE_DIR"] = TMP
os.environ["DISCORD_PAINEL_DB"] = str(Path(TMP) / "teste.db")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import midia_publicacao as mp  # noqa: E402


class TestRedacaoMidia(unittest.TestCase):
    def test_bots_nome_e_arroba_fixos(self):
        self.assertEqual(
            {k: v["apelido"] for k, v in mp.BOTS.items()},
            {"bless-news": "@BLESSNEWS", "jornal": "@JORNALBLESSBRASIL",
             "midias": "@MIDIASBLESS", "redacao": "@REDACAOBLESS"})
        cargos = [v["cargo"] for v in mp.BOTS.values()]
        self.assertEqual(len(set(cargos)), 4)
        self.assertTrue(all(c.isdigit() for c in cargos))

    def test_participantes_nomes_e_mencoes(self):
        lista = mp.normalizar_participantes(
            "Dg_Games, @Maria_Silva; <@123456789012345678>, Dg_Games")
        self.assertEqual(lista, ["@Dg_Games", "@Maria_Silva",
                                 "<@123456789012345678>"])

    def test_publica_com_here_participantes_e_assinatura(self):
        enviados = []
        materia = mp.publicar_materia(
            "jornal", "Praça cheia no Réveillon",
            "A cidade lotou a Praia do Rio para a virada do ano.",
            "Dg_Games, <@123456789012345678>",
            autor_id="999", autor_nome="Dg_Games",
            poster=lambda p: enviados.append(p) or True)
        self.assertTrue(materia["publicado"])
        self.assertTrue(materia["codigo"].startswith("MAT-"))
        payload = enviados[0]
        self.assertTrue(payload["content"].startswith("@here"))
        self.assertIn(f"<@&{mp.BOTS['jornal']['cargo']}>",
                      payload["content"])
        embed = payload["embeds"][0]
        self.assertIn("@JORNALBLESSBRASIL", embed["author"]["name"])
        campos = {f["name"]: f["value"] for f in embed["fields"]}
        self.assertIn("@Dg_Games", campos["👥 PARTICIPARAM DA MATÉRIA"])
        self.assertIn("<@123456789012345678>",
                      campos["👥 PARTICIPARAM DA MATÉRIA"])
        self.assertEqual(payload["allowed_mentions"]["parse"], ["everyone"])
        self.assertEqual(payload["allowed_mentions"]["roles"],
                         [mp.BOTS["jornal"]["cargo"]])
        self.assertEqual(payload["allowed_mentions"]["users"],
                         ["123456789012345678"])

    def test_sem_ip_nem_dado_pessoal(self):
        enviados = []
        mp.publicar_materia(
            "bless-news", "Evento na cidade 144.217.64.5:6797",
            "Compareça! Contato teste@exemplo.com ou discord.gg/abc123 "
            "para saber mais do evento.",
            "Equipe Bless", autor_nome="Redação",
            poster=lambda p: enviados.append(p) or True)
        texto = str(enviados[0])
        self.assertNotIn("144.217.64.5", texto)
        self.assertNotIn("teste@exemplo.com", texto)
        self.assertNotIn("discord.gg", texto)

    def test_sem_participantes_nao_publica(self):
        with self.assertRaises(ValueError):
            mp.publicar_materia("midias", "Título válido",
                                "Texto válido da matéria aqui.", "",
                                poster=lambda p: True)

    def test_fila_sem_token_depois_publica(self):
        materia = mp.publicar_materia(
            "redacao", "Comunicado da redação",
            "A redação informa o horário especial de atendimento.",
            "Equipe Bless", autor_nome="Redação",
            poster=lambda p: False)
        self.assertFalse(materia["publicado"])
        resultado = mp.processar_fila(poster=lambda p: True)
        self.assertGreaterEqual(resultado["publicadas"], 1)
        self.assertEqual(mp.status()["pendentes"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
