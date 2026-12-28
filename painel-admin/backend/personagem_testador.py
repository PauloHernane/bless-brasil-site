#!/usr/bin/env python3
"""Personagem ficticio testador do Bless Brasil.

O Testador_Bless nao e conta de jogador nem usa senha: e o personagem
de teste da manutencao. Ele faz a rota entrada -> cidade -> locais ->
saida/reentrada conferindo os servicos interligados pelo /conecte,
roda a varredura da Bless Guardia, registra bug sem duplicar, relata
para a Lari/bot (escritorio + logs da administracao) e coloca a
correcao proposta na fila segura COR-... para o Paulo aprovar.
Codigo/APK nunca sobe sozinho; cidade so atualiza vazia com aviso 30s.
"""
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

NOME = "🧪 TESTADOR_BLESS"
PERSONAGEM = {
    "nick": "Testador_Bless",
    "papel": "personagem ficticio de teste da manutencao",
    "conta_real": False,
    "senha": None,
}
BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("TESTADOR_DB", STATE / "testador.db"))

CONECTE_DADOS = None   # () -> dict ia_hub.conectar_todos
GUARDIA = None         # manutencao_ia
APK = None             # apk_manutencao
LARI_LOG = None        # (texto) escritorio da Lari
LOG_ADMIN = None       # (texto) logs da administracao/bot
AUDITAR = None

# Rota do personagem: etapa, local, servicos conferidos, o que prova.
ROTA = [
    ("entrada", "🚪 Entrada / login", ["cidade", "apk", "discord"],
     "servidor aceita conexao, APK/update responde, Discord de pe"),
    ("spawn", "🏙️ Spawn / Praca Central", ["cidade", "optiklink"],
     "cidade no ar no host, personagem nasce na praca"),
    ("prefeitura", "🏛️ Prefeitura / governo", ["cidade", "render"],
     "governo, valores e painel respondem"),
    ("hospital", "🏥 Hospital", ["cidade"], "org de saude no ar"),
    ("justica", "⚖️ Delegacia / Forum / Cartorio",
     ["cidade", "cartorio_justica", "tickets"],
     "justica, documentos e tickets interligados"),
    ("comercio", "🛒 Lojas, postos e Bless Market",
     ["cidade", "loja_pix"], "comercio e loja Pix configurados"),
    ("orgs", "🏛️ Organizacoes e faccoes",
     ["cidade", "recrutamento", "bate_ponto"],
     "orgs, recrutamento e ponto ativos"),
    ("cidade_rio", "🌴 Cidade Rio (orla/centro/favela/Cristo)",
     ["cidade"], "distrito Rio carregado no servidor"),
    ("celular", "📱 Celular / menu clicavel / garagem",
     ["render", "discord", "apk"], "menu, painel e APK conversando"),
    ("midia", "🗞️ Jornal, Bless News e musica",
     ["jornal", "bless_news", "musica"], "midias publicando"),
    ("site", "🌐 Site e atualizacao do APK",
     ["site", "github", "apk"], "site no ar e update.json respondendo"),
    ("saida", "🚪 Saida e reentrada", ["cidade", "optiklink", "discord"],
     "sai e volta sem derrubar cidade nem bot"),
]
_lock = threading.Lock()


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS testador_rotas(
      codigo TEXT PRIMARY KEY, ator TEXT, resumo TEXT, falhas INTEGER,
      avisos INTEGER, bugs TEXT, criado_em INTEGER);
    CREATE TABLE IF NOT EXISTS testador_etapas(
      rota TEXT, etapa TEXT, local TEXT, estado TEXT, detalhe TEXT);
    """)
    return con


def _limpar(texto, limite=300):
    texto = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "[ip]",
                   str(texto or ""))
    return texto.strip()[:limite]


def _estados():
    dados = {}
    if CONECTE_DADOS:
        try:
            bruto = CONECTE_DADOS() or {}
            for s in bruto.get("sistemas") or []:
                dados[s.get("id")] = s
        except Exception as exc:
            dados["_erro"] = {"estado": "offline",
                              "detalhe": type(exc).__name__}
    return dados


def _correcao_para_bug(bug_codigo, descricao):
    """Coloca correcao proposta na fila segura da Guardia (COR-...),
    sem duplicar para o mesmo bug. Nunca aplica sozinha."""
    if not GUARDIA:
        return ""
    try:
        for cor in GUARDIA.correcoes_abertas(100):
            if cor.get("bug") == bug_codigo:
                return cor["codigo"]
        agora = int(time.time())
        codigo = "COR-" + secrets.token_hex(3).upper()
        with GUARDIA._lock, GUARDIA.db() as con:
            con.execute(
                "INSERT INTO correcoes_fila VALUES"
                " (?,?,?,?,?,?,'aguardando_aprovacao_fundador',?,?,'')",
                (codigo, "", bug_codigo, "gamemode",
                 GUARDIA.limpar(descricao)[:300], "medio", agora, agora))
        return codigo
    except Exception:
        return ""


def executar_rota(ator, varredura=True):
    """Roda a rota completa e devolve o relatorio em texto."""
    codigo = "ROTA-" + secrets.token_hex(3).upper()
    linhas = [f"{NOME} — rota `{codigo}` do personagem ficticio "
              f"**{PERSONAGEM['nick']}** (sem conta real, sem senha)"]
    if varredura and GUARDIA:
        try:
            r = GUARDIA.varredura()
            linhas.append(f"🔎 Varredura da Guardiã: {r['resumo']}")
        except Exception as exc:
            linhas.append(f"🔎 Varredura falhou ({type(exc).__name__})")
    estados = _estados()
    falhas, avisos, bugs = [], [], []
    etapas = []
    for etapa, local, servicos, prova in ROTA:
        piores = []
        for sid in servicos:
            s = estados.get(sid)
            if not s:
                piores.append((sid, "parcial", "sem conferencia direta"))
            elif s.get("estado") in ("offline", "aguardando"):
                piores.append((sid, s["estado"],
                               s.get("acao_necessaria") or
                               s.get("detalhe") or ""))
            elif s.get("estado") == "parcial":
                piores.append((sid, "parcial", s.get("detalhe") or ""))
        if any(e == "offline" for _s, e, _d in piores):
            estado = "falha"
        elif piores:
            estado = "aviso"
        else:
            estado = "ok"
        detalhe = "; ".join(f"{s}: {e}" + (f" ({_limpar(d, 70)})" if d else "")
                            for s, e, d in piores) or prova
        etapas.append((etapa, local, estado, detalhe))
        icone = {"ok": "✅", "aviso": "🟡", "falha": "🔴"}[estado]
        linhas.append(f"{icone} **{local}** — {detalhe}")
        if estado == "falha":
            falhas.append((etapa, local, detalhe))
        elif estado == "aviso":
            avisos.append((etapa, local, detalhe))
    # Falha vira bug deduplicado + correcao na fila segura.
    for etapa, local, detalhe in falhas:
        if GUARDIA:
            bug, _novo = GUARDIA.registrar_bug(
                "testador", f"Testador_Bless: falha em {local}",
                detalhe, "alta", local)
            cor = _correcao_para_bug(
                bug["codigo"],
                f"Corrigir falha do testador em {local}: {detalhe[:160]}")
            bugs.append((bug["codigo"], cor))
            linhas.append(f"🐞 Bug `{bug['codigo']}` registrado"
                          + (f" · correção segura `{cor}` aguardando "
                             "aprovação do Paulo" if cor else ""))
    if APK:
        try:
            versoes = APK.versoes()
            if versoes:
                v = versoes[0]
                linhas.append(f"📱 APK mais novo: **{v['version_code']} / "
                              f"{v['version_name']}** — "
                              f"{v['status'].replace('_', ' ')}")
        except Exception:
            pass
    resumo = (f"{len(ROTA)} etapas: {len(ROTA) - len(falhas) - len(avisos)}"
              f" ok, {len(avisos)} aviso(s), {len(falhas)} falha(s)")
    linhas.append(f"🧾 **Resumo:** {resumo}.")
    if falhas:
        linhas.append("🛠️ Correção segura: bug registrado sem duplicar e "
                      "COR-... na fila; Paulo aprova na central, gera "
                      "teste e só promove depois de andar na cidade.")
    else:
        linhas.append("✅ Entrada, cidade, locais e saída conferidos sem "
                      "falha dura. Avisos são pendências conhecidas "
                      "(ex.: token do bot no Render).")
    texto = "\n".join(linhas)[:1950]
    with _lock, db() as con:
        con.execute("INSERT INTO testador_rotas VALUES (?,?,?,?,?,?,?)",
                    (codigo, str(ator)[:80], resumo, len(falhas),
                     len(avisos),
                     ",".join(b for b, _c in bugs), int(time.time())))
        con.executemany(
            "INSERT INTO testador_etapas VALUES (?,?,?,?,?)",
            [(codigo, e, l, est, _limpar(d)) for e, l, est, d in etapas])
    # Relata para a Lari e para o bot/logs da administracao.
    relatorio = (f"{NOME} rota `{codigo}`: {resumo}."
                 + (f" Bugs: {', '.join(b for b, _c in bugs)}."
                    if bugs else " Sem falha dura."))
    for destino in (LARI_LOG, LOG_ADMIN):
        if destino:
            try:
                destino(relatorio)
            except Exception:
                pass
    if AUDITAR:
        AUDITAR(ator, "personagem_testador:rota", resumo)
    return texto


def texto_status():
    with db() as con:
        ult = con.execute(
            "SELECT * FROM testador_rotas ORDER BY criado_em DESC"
            " LIMIT 1").fetchone()
        total = con.execute(
            "SELECT COUNT(*) c FROM testador_rotas").fetchone()["c"]
    linhas = [f"{NOME} — personagem ficticio **{PERSONAGEM['nick']}**",
              "Sem conta real e sem senha. Rota: entrada → spawn/praça → "
              "prefeitura → hospital → delegacia/fórum/cartório → lojas/"
              "postos → orgs → Cidade Rio → celular/garagem → jornal/"
              "news/música → site/update → saída e reentrada.",
              f"🧾 Rotas já feitas: **{total}**"]
    if ult:
        quando = time.strftime("%d/%m %H:%M",
                               time.localtime(ult["criado_em"]))
        linhas.append(f"Última rota `{ult['codigo']}` em {quando}: "
                      f"{ult['resumo']}")
    else:
        linhas.append("Nenhuma rota ainda. Toque em RODAR TESTADOR.")
    linhas.append("Falha vira bug sem duplicar + correção COR-... na fila "
                  "segura; relatório vai para a Lari e logs do bot.")
    return "\n".join(linhas)[:1950]


def texto_historico(limite=10):
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM testador_rotas ORDER BY criado_em DESC LIMIT ?",
            (limite,))]
    if not rows:
        return f"{NOME} — nenhuma rota registrada ainda."
    linhas = [f"{NOME} — 📜 ROTAS"]
    for r in rows:
        quando = time.strftime("%d/%m %H:%M", time.localtime(r["criado_em"]))
        linhas.append(f"• `{r['codigo']}` {quando} {r['resumo']}"
                      + (f" · bugs {r['bugs']}" if r["bugs"] else ""))
    return "\n".join(linhas)[:1950]
