import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))
os.environ["BANKER_DB_PATH"] = str(
    Path(tempfile.mkdtemp()) / "diamantes.db")
os.environ["BANKER_TAXA_TRANSFERENCIA_PCT"] = "1"

import banker  # noqa: E402
import tablet  # noqa: E402


def creditar_diamantes(nick, qtd):
    """Simula diamantes.creditar: mesmo ledger, sem segundo saldo."""
    con = sqlite3.connect(banker.DB_PATH)
    con.execute(
        "CREATE TABLE IF NOT EXISTS diamantes_ledger ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, nick TEXT NOT NULL,"
        "servidor TEXT NOT NULL DEFAULT 'brasilia', delta INTEGER NOT NULL,"
        "motivo TEXT, referencia TEXT, criado_em INTEGER NOT NULL)")
    con.execute("INSERT INTO diamantes_ledger(nick,servidor,delta,motivo,"
                "referencia,criado_em) VALUES(?,?,?,?,?,0)",
                (nick, "brasilia", qtd, "doacao confirmada", "TESTE"))
    con.commit()
    con.close()


class TestBanker(unittest.TestCase):
    def deposito(self, nick, valor, chave):
        op = banker.operacao("deposito", nick, valor,
                             idempotency_key=chave)
        self.assertEqual(op["status"], "PENDENTE_JOGO")
        self.assertTrue(op["protocolo"].startswith("BBR-BAN-"))
        return banker.confirmar(op["protocolo"], "aplicado")

    def test_deposito_so_credita_apos_confirmar_e_idempotente(self):
        op = banker.operacao("deposito", "Ana_Silva", 10000,
                             idempotency_key="dep-1")
        self.assertEqual(banker.saldo("Ana_Silva")["dinheiro"], 0)
        fim = banker.confirmar(op["protocolo"], "aplicado")
        self.assertEqual(fim["status"], "CONCLUIDO")
        self.assertEqual(fim["dinheiro"], 10000)
        de_novo = banker.confirmar(op["protocolo"], "aplicado")
        self.assertEqual(de_novo["dinheiro"], 10000)
        repetida = banker.operacao("deposito", "Ana_Silva", 10000,
                                   idempotency_key="dep-1")
        self.assertEqual(repetida["protocolo"], op["protocolo"])
        self.assertEqual(banker.saldo("Ana_Silva")["dinheiro"], 10000)
        with self.assertRaises(ValueError):
            banker.operacao("deposito", "Ana_Silva", 999,
                            idempotency_key="dep-1")

    def test_saque_reserva_e_estorno(self):
        self.deposito("Bruno_Lima", 5000, "dep-2")
        op = banker.operacao("saque", "Bruno_Lima", 2000,
                             idempotency_key="saq-1")
        self.assertEqual(op["dinheiro"], 3000)
        fim = banker.confirmar(op["protocolo"], "falhou")
        self.assertEqual(fim["status"], "ESTORNADO")
        self.assertEqual(fim["dinheiro"], 5000)
        with self.assertRaises(ValueError):
            banker.operacao("saque", "Bruno_Lima", 999999,
                            idempotency_key="saq-2")

    def test_transferencia_com_taxa_e_sem_saldo_negativo(self):
        self.deposito("Carla_Reis", 10000, "dep-3")
        op = banker.operacao("transferencia", "Carla_Reis", 4000,
                             destino="Diego_Melo",
                             idempotency_key="trf-1")
        self.assertEqual(op["taxa"], 40)
        self.assertEqual(op["dinheiro"], 5960)
        self.assertEqual(banker.saldo("Diego_Melo")["dinheiro"], 4000)
        with self.assertRaises(ValueError):
            banker.operacao("transferencia", "Carla_Reis", 100,
                            destino="Carla_Reis",
                            idempotency_key="trf-2")
        with self.assertRaises(ValueError):
            banker.operacao("transferencia", "Diego_Melo", 99999,
                            destino="Carla_Reis",
                            idempotency_key="trf-3")

    def test_diamantes_mesma_carteira_sem_duplicar(self):
        creditar_diamantes("Elisa_Paz", 100)
        self.assertEqual(banker.saldo("Elisa_Paz")["diamantes"], 100)
        op = banker.operacao("transferencia", "Elisa_Paz", 30,
                             destino="Fabio_Rua", moeda="diamantes",
                             idempotency_key="dia-1")
        self.assertEqual(op["diamantes"], 70)
        self.assertEqual(banker.saldo("Fabio_Rua")["diamantes"], 30)
        extrato = banker.extrato("Elisa_Paz")
        self.assertTrue(any(i["moeda"] == "diamantes"
                            and i["delta"] == -30
                            for i in extrato["extrato"]))

    def test_emprestimo_e_pagamento(self):
        op = banker.operacao("emprestimo", "Gabi_Nunes", 10000,
                             idempotency_key="emp-1")
        self.assertEqual(op["dinheiro"], 10000)
        self.assertEqual(op["emprestimo"]["restante"], 11000)
        with self.assertRaises(ValueError):
            banker.operacao("emprestimo", "Gabi_Nunes", 1000,
                            idempotency_key="emp-2")
        self.deposito("Gabi_Nunes", 5000, "dep-4")
        pag = banker.operacao("pagamento_emprestimo", "Gabi_Nunes",
                              11000, idempotency_key="pag-1")
        self.assertIsNone(pag["emprestimo"])
        self.assertEqual(pag["dinheiro"], 4000)

    def test_ajuste_staff_e_limites(self):
        op = banker.ajuste_staff("Heitor_Vaz", "dinheiro", 7000,
                                 motivo="evento",
                                 idempotency_key="adj-1")
        self.assertEqual(op["dinheiro"], 7000)
        with self.assertRaises(ValueError):
            banker.ajuste_staff("Heitor_Vaz", "dinheiro", -99999,
                                idempotency_key="adj-2")
        with self.assertRaises(ValueError):
            banker.operacao("saque", "Heitor_Vaz", 0,
                            idempotency_key="lim-1")
        with self.assertRaises(ValueError):
            banker.operacao("saque", "Heitor_Vaz", 500001,
                            idempotency_key="lim-2")
        with self.assertRaises(ValueError):
            banker.operacao("saque", "Heitor_Vaz", 100)

    def test_rotas_e_formato_texto_pawn(self):
        status, corpo, texto = banker.tratar_rota(
            "/gamemode/banker/operacao",
            {"tipo": "deposito", "nick": "Igor_Teste", "valor": 3000,
             "idempotency_key": "rota-1", "formato": "texto"})
        self.assertEqual(status, 200)
        self.assertTrue(texto)
        self.assertTrue(corpo.startswith("OK|BBR-BAN-"))
        status, corpo, _ = banker.tratar_rota(
            "/apk/banker", {}, {"nick": ["Igor_Teste"]})
        self.assertEqual(status, 200)
        self.assertIn("extrato", corpo)
        status, corpo, texto = banker.tratar_rota(
            "/gamemode/banker/pendentes", {"formato": "texto"})
        self.assertIn("PEN|BBR-BAN-", corpo)

    def test_tablet_sem_territorio_falso(self):
        payload = tablet.montar(nick="Ana_Silva",
                                banker={"dinheiro": 1})
        self.assertEqual(payload["territorios"], [])
        self.assertTrue(payload["territorios_aviso"])
        self.assertTrue(payload["guias"])


if __name__ == "__main__":
    unittest.main()
