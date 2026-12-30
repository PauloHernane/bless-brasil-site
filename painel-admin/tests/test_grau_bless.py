import os, sys, tempfile, time, unittest
from pathlib import Path

os.environ["PAINEL_STATE_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import grau_bless as g


class T(unittest.TestCase):
    def setUp(self):
        g.DB_PATH = Path(tempfile.mkdtemp()) / "grau.db"
        self.agora = int(time.time())

    def test_garagem_catalogo_pedido_e_config(self):
        cat = g.garagem_catalogo()
        cats = {c["categoria"] for c in cat["categorias"]}
        self.assertEqual(cats, {"altura", "cambagem", "rodas", "pintura",
                                "neon", "som"})
        r = g.garagem_pedido("Paulo", "moto", {"altura": "ar", "neon": "rgb",
                                               "som": "paredao"})
        self.assertRegex(r["protocolo"], r"^BBR-GAR-[A-Z0-9]{6}$")
        self.assertEqual(r["total"], 3200 + 1600 + 3500)
        self.assertEqual(r["status"], "PENDENTE_APLICAR")
        salva = g.garagem_catalogo("paulo", "moto")["config_salva"]
        self.assertEqual(salva["altura"], "ar")
        self.assertEqual(len(g.garagem_fila()), 1)
        self.assertTrue(g.garagem_marcar_aplicado(r["protocolo"]))
        self.assertEqual(g.garagem_fila(), [])
        with self.assertRaises(ValueError):
            g.garagem_pedido("Paulo", "moto", {"altura": "voando"})
        with self.assertRaises(ValueError):
            g.garagem_pedido("Paulo", "moto", {"altura": "original"})

    def test_grau_anti_fraude_cooldown_teto_e_ranking(self):
        # Cliente pede 99999; servidor aceita so duracao*25 = 250.
        r = g.grau_registrar_pontos("Ana", 99999, duracao_seg=10, angulo=45,
                                    velocidade=80, chave="k1",
                                    agora=self.agora)
        self.assertEqual(r["pontos_aceitos"], 250)
        # Idempotencia: mesma chave nao soma de novo.
        r2 = g.grau_registrar_pontos("Ana", 250, duracao_seg=10, chave="k1",
                                     agora=self.agora + 1)
        self.assertTrue(r2["duplicado"])
        # Cooldown de 20s.
        with self.assertRaises(ValueError):
            g.grau_registrar_pontos("Ana", 100, duracao_seg=10,
                                    agora=self.agora + 5)
        # Angulo/velocidade/duracao implausiveis.
        for kw in ({"duracao_seg": 1}, {"duracao_seg": 10, "angulo": 5},
                   {"duracao_seg": 10, "velocidade": 400}):
            with self.assertRaises(ValueError):
                g.grau_registrar_pontos("Beto", 100, agora=self.agora, **kw)
        g.grau_registrar_pontos("Beto", 500, duracao_seg=30,
                                agora=self.agora)
        ranking = g.grau_ranking("dia", agora=self.agora)["ranking"]
        self.assertEqual([(x["nick"], x["pontos"]) for x in ranking],
                         [("Beto", 500), ("Ana", 250)])
        with self.assertRaises(ValueError):
            g.grau_ranking("ano")

    def test_encontros_foto_codigo_visual_e_entrada(self):
        e = g.encontro_criar("Ana", "Encontro de motos", "Eixao",
                             foto_url="https://exemplo.com/foto.jpg",
                             quando=self.agora + 7200)
        self.assertRegex(e["codigo_visual"], r"^BLESS-[A-Z0-9]{4}$")
        with self.assertRaises(ValueError):
            g.encontro_criar("Ana", "X encontro", foto_url="http://inseguro")
        entrada = g.encontro_entrar("Beto", e["codigo"].lower())
        self.assertEqual(entrada["membros"], 2)
        self.assertTrue(g.encontro_entrar("Beto", e["codigo"])["ja_estava"])
        lista = g.encontros_listar(agora=self.agora)["encontros"]
        self.assertEqual(lista[0]["codigo_visual"], e["codigo"])
        self.assertEqual(lista[0]["foto_url"],
                         "https://exemplo.com/foto.jpg")

    def test_desafios_diarios_progresso_resgate_unico_e_fila(self):
        dados = g.desafios_diarios("Ana", agora=self.agora)
        self.assertEqual(len(dados["desafios"]), 3)
        # Deterministico no mesmo dia.
        self.assertEqual([d["desafio"] for d in dados["desafios"]],
                         [d["desafio"] for d in
                          g.desafios_diarios(agora=self.agora)["desafios"]])
        alvo = dados["desafios"][0]
        with self.assertRaises(ValueError):  # sem progresso nao resgata
            g.desafio_resgatar("Ana", alvo["desafio"], agora=self.agora)
        # Gera progresso suficiente para qualquer metrica do dia.
        for i in range(25):  # 25 manobras x 200 = 5.000 pontos (teto dia ok)
            g.grau_registrar_pontos("Ana", 200, duracao_seg=40,
                                    agora=self.agora - 3600 + i * 60)
        e = g.encontro_criar("Dono", "Role de hoje", quando=self.agora + 3600)
        g.encontro_entrar("Ana", e["codigo"])
        g.garagem_pedido("Ana", "moto", {"neon": "azul"})
        dados = g.desafios_diarios("Ana", agora=self.agora)
        for d in dados["desafios"]:
            self.assertTrue(d["concluido"], d)
            r = g.desafio_resgatar("Ana", d["desafio"], agora=self.agora)
            self.assertIn(r["recompensa"]["tipo"], ("diamantes", "money"))
            with self.assertRaises(ValueError):  # resgate unico
                g.desafio_resgatar("Ana", d["desafio"], agora=self.agora)
        fila = g.recompensas_fila()
        self.assertEqual(len(fila), 3)
        self.assertTrue(g.recompensa_marcar_entregue(fila[0]["protocolo"]))
        self.assertEqual(len(g.recompensas_fila()), 2)

    def test_sala_privada_codigo_expira_e_lotacao(self):
        s = g.sala_criar("Ana", "Treino de grau", capacidade=2,
                         expira_min=60)
        self.assertRegex(s["codigo"], r"^[A-Z0-9]{6}$")
        self.assertGreater(s["expira_em"], self.agora)
        entrada = g.sala_entrar("Beto", s["codigo"].lower())
        self.assertEqual(entrada["membros"], ["Ana", "Beto"])
        with self.assertRaises(ValueError):  # cheia
            g.sala_entrar("Cida", s["codigo"])
        info = g.sala_info(s["codigo"])
        self.assertEqual(info["dono"], "Ana")
        with self.assertRaises(ValueError):  # expirada
            g.sala_entrar("Davi", s["codigo"], agora=s["expira_em"] + 1)
        with self.assertRaises(ValueError):
            g.sala_criar("Ana", expira_min=99999)


if __name__ == "__main__":
    unittest.main()
