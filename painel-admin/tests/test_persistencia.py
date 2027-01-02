#!/usr/bin/env python3
"""Testes da persistencia (sem rede: Discord mockado)."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TMP = tempfile.mkdtemp(prefix="bless-persistencia-")
os.environ["PAINEL_STATE_DIR"] = TMP
os.environ["BLESS_BACKUP_CHAVE"] = "chave-de-teste-nao-real"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
import persistencia  # noqa: E402


def criar_contas():
    estado = Path(TMP)
    estado.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(estado / "admin-contas.db")
    con.execute("CREATE TABLE admin_usuarios(id INTEGER PRIMARY KEY,"
                " login TEXT, senha_hash TEXT, papel TEXT)")
    con.execute("INSERT INTO admin_usuarios VALUES(1,'Dg_Games',"
                "'pbkdf2_sha256$310000$aa$bb','fundador')")
    con.commit(); con.close()
    con = sqlite3.connect(estado / "contas-jogador.db")
    con.execute("CREATE TABLE contas_jogador(id TEXT PRIMARY KEY,"
                " nick TEXT, senha_hash TEXT)")
    con.execute("INSERT INTO contas_jogador VALUES('BBR-ACC-1','Jogador1',"
                "'pbkdf2_sha256$310000$cc$dd')")
    con.commit(); con.close()


class PersistenciaTest(unittest.TestCase):
    def setUp(self):
        for arquivo in Path(TMP).glob("*"):
            arquivo.unlink()
        persistencia._ultimo_hash = ""

    def test_criptografia_roundtrip_e_adulteracao(self):
        pacote = persistencia.criptografar(b"segredo-de-teste")
        self.assertNotIn(b"segredo-de-teste", pacote)
        self.assertEqual(persistencia.descriptografar(pacote),
                         b"segredo-de-teste")
        adulterado = pacote[:-1] + bytes([pacote[-1] ^ 1])
        with self.assertRaises(ValueError):
            persistencia.descriptografar(adulterado)
        with self.assertRaises(ValueError):
            persistencia.descriptografar(pacote, segredo=b"outra-chave")

    def test_backup_restaura_contas_e_senhas_hash(self):
        criar_contas()
        capturado = {}

        def discord_falso(metodo, caminho, dados=None, cabecalhos=None,
                          timeout=30):
            capturado["corpo"] = dados
            return {"id": "1"}

        with mock.patch.object(persistencia, "_discord", discord_falso):
            resultado = persistencia.enviar_backup("teste")
        self.assertTrue(resultado["enviado"])
        corpo = capturado["corpo"]
        self.assertIn(persistencia.MARCA.encode(), corpo)
        self.assertNotIn(b"Dg_Games", corpo)  # tudo criptografado

        # Extrai o anexo do multipart e simula disco apagado.
        inicio = corpo.index(b"BBRBK1")
        fim = corpo.rindex(b"\r\n--")
        pacote = corpo[inicio:fim]
        for arquivo in Path(TMP).glob("*.db"):
            arquivo.unlink()
        self.assertTrue(persistencia.estado_local_vazio())
        with mock.patch.object(persistencia,
                               "_baixar_backups",
                               return_value=iter([pacote])):
            restauracao = persistencia.restaurar_se_preciso()
        self.assertTrue(restauracao["restaurado"])
        con = sqlite3.connect(Path(TMP) / "admin-contas.db")
        linha = con.execute("SELECT login, papel FROM admin_usuarios"
                            ).fetchone()
        con.close()
        self.assertEqual(linha, ("Dg_Games", "fundador"))
        self.assertFalse(persistencia.estado_local_vazio())

    def test_nao_sobrescreve_estado_existente(self):
        criar_contas()
        with mock.patch.object(persistencia,
                               "_baixar_backups") as baixar:
            resultado = persistencia.restaurar_se_preciso()
        self.assertFalse(resultado["restaurado"])
        baixar.assert_not_called()

    def test_interruptor_manutencao_persiste_no_backup(self):
        criar_contas()
        persistencia.manutencao_definir(True, "Dg_Games", "teste")
        self.assertTrue(persistencia.sistema_desligado())
        dados_zip, _ = persistencia._snapshot_zip()
        for arquivo in Path(TMP).glob("*"):
            arquivo.unlink()
        persistencia._restaurar_zip(dados_zip)
        estado = persistencia.manutencao_estado()
        self.assertTrue(estado["desligado"])
        self.assertEqual(estado["por"], "Dg_Games")
        persistencia.manutencao_definir(False, "Dg_Games")
        self.assertFalse(persistencia.sistema_desligado())

    def test_sem_backup_primeira_vez_nao_quebra(self):
        with mock.patch.object(persistencia,
                               "_baixar_backups",
                               return_value=iter([])), \
                mock.patch.object(persistencia,
                                  "_continuar_busca_admins") as busca:
            resultado = persistencia.restaurar_se_preciso()
        self.assertTrue(resultado["ok"])
        self.assertFalse(resultado["restaurado"])
        # Admin faltando apos o teto de boot: busca longa em segundo
        # plano, sem travar a porta nem apagar o login do fundador.
        busca.assert_called_once_with()



class PersistenciaContaSiteTest(unittest.TestCase):
    def setUp(self):
        for arquivo in Path(TMP).glob("*"):
            arquivo.unlink()
        persistencia._ultimo_hash = ""

    def test_backup_vazio_nao_esconde_backup_com_conta(self):
        # Estado vazio nao posta backup novo.
        with mock.patch.object(persistencia, "_discord") as discord:
            resultado = persistencia.enviar_backup("automatico")
        self.assertFalse(resultado["enviado"])
        discord.assert_not_called()

        # Backup bom antigo + backup vazio mais novo: restaura o bom.
        criar_contas()
        dados_bom, _ = persistencia._snapshot_zip()
        pacote_bom = persistencia.criptografar(dados_bom)
        for arquivo in Path(TMP).glob("*.db"):
            arquivo.unlink()
        dados_vazio, _ = persistencia._snapshot_zip()
        pacote_vazio = persistencia.criptografar(dados_vazio)
        with mock.patch.object(
                persistencia, "_baixar_backups",
                return_value=iter([pacote_vazio, pacote_bom])):
            restauracao = persistencia.restaurar_se_preciso()
        self.assertTrue(restauracao["restaurado"])
        self.assertEqual(restauracao["contas"]["jogadores"], 1)
        self.assertEqual(restauracao["backups_vazios_ignorados"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
