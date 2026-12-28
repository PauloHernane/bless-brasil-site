#!/usr/bin/env python3
"""MANUTENCAO UNIFICADA - central privada do Paulo no Discord.

Interliga APK, site, cidade/servidor, Discord/bot, Render/painel,
GitHub, OptikLink, loja Pix, jornal, Bless News, musica, tickets,
recrutamento, bate-ponto, cartorio/justica, IA/Lari/Guardia e o jogo
proprio Bless Brasil Brasilia num local so, somente o fundador.

Nao duplica os sistemas: le o status pelo IA Hub (/conecte), registra
bug/atualizacao pela fila da manutencao do APK/Guardia, corrige pela
fila segura COR-..., liga/desliga sistema pelo BOT MANUTENCAO e mantem
historico proprio (UNI-...). Codigo/APK nunca sobe sozinho; cidade so
atualiza vazia com aviso de 30s; segredos nunca aparecem aqui.
"""
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

NOME = "🧭 MANUTENÇÃO UNIFICADA"
BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("MANUTENCAO_UNIFICADA_DB",
                              STATE / "manutencao_unificada.db"))

# Ganchos ligados pelo discord_painel.
APK = None            # apk_manutencao
BOT = None            # bot_manutencao
GUARDIA = None        # manutencao_ia
CORRETOR_BOTS = None  # corretor_bots
CONECTE_DADOS = None  # () -> dict ia_hub.conectar_todos
CONECTE_TEXTO = None  # () -> texto /conecte
AVISOS = None         # avisos_admin
AUDITAR = None
LOG_ADMIN = None

SITE = "https://paulohernane.github.io/bless-brasil-site/"
REPO = "https://github.com/PauloHernane/bless-brasil-site"
PAINEL = "https://bless-brasil-painel-admin.onrender.com"

# Registro unico: id -> (nome, onde mora, link publico/privado, liga com)
SERVICOS = {
    "apk": ("📱 APK Bless Brasil", "GitHub Releases + update.json",
            REPO + "/releases", "site, cidade, manutencao APK"),
    "site": ("🌐 Site oficial", "GitHub Pages", SITE,
             "APK/update, jornal, Bless News"),
    "github": ("📦 GitHub (site + backend)", "PauloHernane/bless-brasil-site",
               REPO, "site, Render, APK"),
    "cidade": ("🏙️ Cidade / servidor SA-MP", "OptikLink (open.mp)",
               "https://api.open.mp/servers",
               "APK, Discord, painel, tickets, cartorio"),
    "optiklink": ("🖥️ OptikLink (host da cidade)", "control.optiklink.net",
                  "https://control.optiklink.net/server/dc741216",
                  "cidade, painel"),
    "discord": ("💬 Discord + bot Bless Brasil", "Discord geral",
                "https://discord.gg/7mhhkv5XW",
                "cidade, loja, tickets, Lari, manutencoes"),
    "render": ("👑 Render / painel e backend", "bless-brasil-painel-admin",
               PAINEL, "Discord, cidade, loja, IA Hub"),
    "ia_hub": ("🔌 IA Hub (/conecte)", "REST/OpenAPI/MCP no Render",
               PAINEL + "/.well-known/bless-ia.json",
               "todos os sistemas, outra IA"),
    "loja_pix": ("🛒 Loja Pix direto", "Discord + backend + cidade",
                 PAINEL, "Discord, cidade, confirmacao manual do Paulo"),
    "jornal": ("🗞️ Jornal Bless Brasil", "Discord, site e bancas no jogo",
               PAINEL + "/jornal.json", "site, Discord, cidade"),
    "bless_news": ("📺 Bless News", "Discord, site e cidade",
                   PAINEL + "/bless-news.json", "site, Discord, cidade"),
    "musica": ("🎵 Musica / salas Spotify", "Discord", "",
               "Discord, bot"),
    "tickets": ("🎫 Tickets jogo <-> Discord", "cidade + Discord", "",
                "cidade, Discord, avisos admin"),
    "recrutamento": ("📝 Recrutamento de lideres", "Discord + backend", "",
                     "Discord, orgs, IA"),
    "bate_ponto": ("🕐 Bate-ponto", "cidade + Discord + painel", "",
                   "cidade, Discord, orgs"),
    "cartorio": ("🏛️ Cartorio e Justica", "cidade + Discord", "",
                 "cadastro, documentos, audiências, presos"),
    "lari": ("👑 Lari (IA maior)", "escritorio privado no Discord", "",
             "bot, Guardia, BOT MANUTENCAO, APK, monitoramento"),
    "guardia": ("🤖 Bless Guardia", "bugs e fila segura", "",
                "APK, cidade, tickets, /muse, correcoes"),
    "bot_manutencao": ("🛠️ BOT MANUTENCAO", "Discord, so fundador", "",
                       "cidade, orgs, sistemas, Discord"),
    "apk_manutencao": ("📱 Manutencao do APK", "pasta privada Discord", "",
                       "APK, bugs, versoes, rollback"),
    "avisos_admin": ("🔔 Avisos da administracao", "cidade + Discord", "",
                     "cidade, Discord, tickets"),
    "jogo_proprio": ("🎮 Bless Brasil Brasilia", "jogo proprio (Godot)", "",
                     "arquivo privado, APK futuro, Altare"),
    "arquivo_privado": ("🔐 Arquivo do Criador", "Discord privado", "",
                        "todos os arquivos do projeto, so Paulo"),
    "testador": ("🧪 Testador_Bless (personagem ficticio)",
                 "rota entrada/cidade/locais/saida", "",
                 "Lari, Guardia, bot, fila segura de correcao"),
    "corretor_bots": ("🩺 Corretor dos Bots",
                      "diagnostico/autocorrecao segura/logs", "",
                      "Discord, Lari, Guardia, filas, permissoes"),
}
_lock = threading.Lock()


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS uni_operacoes(
      codigo TEXT PRIMARY KEY, acao TEXT, servico TEXT, detalhe TEXT,
      resultado TEXT, ator TEXT, criado_em INTEGER);
    """)
    return con


def _limpar(texto, limite=400):
    texto = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "[ip]",
                   str(texto or ""))
    texto = re.sub(r"(?i)(token|senha|secret|webhook|chave)\s*[:=]\s*\S+",
                   r"\1=[oculto]", texto)
    return texto.strip()[:limite]


def _registrar(acao, servico, detalhe, resultado, ator):
    codigo = "UNI-" + secrets.token_hex(3).upper()
    with _lock, db() as con:
        con.execute("INSERT INTO uni_operacoes VALUES (?,?,?,?,?,?,?)",
                    (codigo, acao, servico, _limpar(detalhe, 300),
                     _limpar(resultado, 300), str(ator)[:80],
                     int(time.time())))
    if AUDITAR:
        AUDITAR(ator, f"manutencao_unificada:{acao}",
                _limpar(f"{servico}: {detalhe}", 200))
    if LOG_ADMIN:
        LOG_ADMIN(f"{NOME} `{codigo}` **{acao}** [{servico}] "
                  f"{_limpar(detalhe, 160)} → {_limpar(resultado, 160)}"
                  f" (por {ator})")
    return codigo


def _servico(texto):
    sid = re.sub(r"[^a-z0-9]+", "_",
                 str(texto or "").strip().lower()).strip("_")
    aliases = {"servidor": "cidade", "jogo": "cidade", "bot": "discord",
               "loja": "loja_pix", "pix": "loja_pix",
               "news": "bless_news", "brasilia": "jogo_proprio",
               "painel": "render", "hub": "ia_hub",
               "conecte": "ia_hub", "justica": "cartorio",
               "avisos": "avisos_admin", "arquivo": "arquivo_privado",
               "bots": "corretor_bots", "corretor": "corretor_bots"}
    sid = aliases.get(sid, sid)
    if sid not in SERVICOS:
        raise ValueError("SERVICO NAO ENCONTRADO. Use um destes: "
                         + ", ".join(SERVICOS) + ".")
    return sid


def texto_mapa():
    linhas = [f"{NOME} — 🗺️ MAPA DE TODOS OS SERVIÇOS INTERLIGADOS",
              "Um local só, privado, somente o Paulo. Sem senha/token/chave."]
    for sid, (nome, onde, link, liga) in SERVICOS.items():
        linhas.append(f"• **{nome}** (`{sid}`) — {onde}; liga com: {liga}"
                      + (f"\n  {link}" if link else ""))
    linhas.append("Fluxo: APK entra na cidade → cidade fala com painel/"
                  "Discord → Discord atende player → site entrega APK/"
                  "update e notícias → Render roda o backend → Lari/"
                  "Guardiã/BOT MANUTENÇÃO cuidam dos bugs.")
    return "\n".join(linhas)[:1950]


def texto_status(ator=""):
    linhas = [f"{NOME} — 🔐 SOMENTE O PAULO",
              "APK, site, cidade e todos os serviços interligados."]
    if CONECTE_DADOS:
        try:
            dados = CONECTE_DADOS() or {}
            resumo = dados.get("resumo") or {}
            linhas.append(
                f"🔌 /conecte: 🟢 {resumo.get('conectado', 0)} · "
                f"🟡 {resumo.get('parcial', 0)} · "
                f"🟠 {resumo.get('aguardando', 0)} · "
                f"🔴 {resumo.get('offline', 0)} offline "
                f"({len(dados.get('sistemas') or [])} sistemas)")
            ruins = [s for s in dados.get("sistemas") or []
                     if s.get("estado") in ("offline", "aguardando")]
            for s in ruins[:6]:
                linhas.append(f"⚠️ **{s.get('nome')}** — "
                              f"{s.get('estado')}: "
                              f"{str(s.get('acao_necessaria') or s.get('detalhe') or '')[:110]}")
        except Exception as exc:
            linhas.append(f"🔌 /conecte falhou ({type(exc).__name__}); "
                          "use o botão CONECTE TUDO.")
    if APK:
        try:
            for v in APK.versoes()[:2]:
                linhas.append(f"📱 APK **{v['version_code']} / "
                              f"{v['version_name']}** — "
                              f"{v['status'].replace('_', ' ')}")
            linhas.append(f"📥 Tarefas abertas: "
                          f"**{len(APK.tarefas_abertas(100))}**")
        except Exception:
            pass
    if GUARDIA:
        try:
            linhas.append(f"🐞 Bugs abertos: **{len(GUARDIA.bugs_abertos(100))}**"
                          f" · correções na fila: "
                          f"**{len(GUARDIA.correcoes_abertas(100))}**"
                          f" · atualizações na fila: **{len(GUARDIA.fila())}**")
        except Exception:
            pass
    if BOT:
        try:
            estados = BOT.sistemas()
            desligados = [k for k, v in estados.items() if not v["ativo"]]
            linhas.append("⚙️ Sistemas da cidade: "
                          + (f"desligados: {', '.join(desligados)}"
                             if desligados else "todos ligados"))
        except Exception:
            pass
    if CORRETOR_BOTS:
        try:
            st = CORRETOR_BOTS.status()
            linhas.append(
                f"🩺 Corretor dos Bots: {st['erros_abertos']} erro(s) "
                f"aberto(s), {st['correcoes_abertas']} correção(ões) "
                f"na fila, {st['bots_vigiados']} bots/sistemas")
        except Exception:
            pass
    if AVISOS:
        try:
            st = AVISOS.status()
            linhas.append(f"🔔 Avisos admin: {st['registrados']} eventos, "
                          f"{st['pendentes']} aguardando envio")
        except Exception:
            pass
    linhas.append("🔒 Regra: código/APK nunca sobe sozinho; cidade só "
                  "atualiza vazia com aviso de 30s; bot só obedece ao Paulo.")
    if ator:
        _registrar("status", "todos", "status unificado", "ok", ator)
    return "\n".join(linhas)[:1950]


def texto_conecte(ator=""):
    if not CONECTE_TEXTO:
        raise ValueError("IA Hub nao ligado nesta central.")
    texto = CONECTE_TEXTO()
    if ator:
        _registrar("conecte", "todos", "/conecte unificado", "ok", ator)
    return texto[:1950]


def varredura(ator):
    if not APK:
        raise ValueError("Manutencao do APK nao ligada.")
    texto = APK.varredura_geral(ator)
    _registrar("varredura", "todos", "varredura geral unificada", "ok", ator)
    return texto[:1950]


def registrar_bug(servico, titulo, detalhe, severidade, ator):
    sid = _servico(servico)
    # A fila de bugs vive na manutencao do APK/Guardia; servicos fora
    # da lista dela entram como "ia" com o nome real no titulo.
    destino = sid if sid in getattr(APK, "SISTEMAS", {}) else "ia"
    texto = APK.registrar_bug(destino, f"[{SERVICOS[sid][0]}] {titulo}",
                              detalhe, severidade, ator)
    _registrar("registrar_bug", sid, titulo, "bug na fila", ator)
    return texto


def pedir_atualizacao(servico, descricao, ator):
    sid = _servico(servico)
    destino = sid if sid in getattr(APK, "SISTEMAS", {}) else "ia"
    texto = APK.pedir_atualizacao(
        destino, f"[{SERVICOS[sid][0]}] {descricao}", ator)
    _registrar("pedir_atualizacao", sid, descricao, "tarefa aberta", ator)
    return texto


def corrigir(codigo_cor, ator):
    texto = APK.corrigir_bug(codigo_cor, ator)
    _registrar("corrigir", "todos", str(codigo_cor).upper(),
               "correcao aprovada na fila segura", ator)
    return texto


def sistema_definir(servico, ativo, ator):
    sid = _servico(servico)
    if not BOT:
        raise ValueError("BOT MANUTENCAO nao ligado.")
    # BOT MANUTENCAO conhece os sistemas da cidade/Discord; os demais
    # ficam registrados como ordem acompanhada, sem fingir execucao.
    try:
        texto = BOT.sistema_definir(sid, bool(ativo), ator)
    except Exception:
        estado = "ativar" if ativo else "desativar"
        texto = (f"📥 Ordem registrada para **{estado} {SERVICOS[sid][0]}**. "
                 "Este serviço não tem interruptor direto no BOT "
                 "MANUTENÇÃO; a ordem ficou no histórico unificado para "
                 "execução acompanhada, sem fingir que já mudou.")
    _registrar("sistema_ativar" if ativo else "sistema_desativar",
               sid, SERVICOS[sid][0], "ok", ator)
    return texto


def texto_tarefas():
    if not APK:
        return f"{NOME} — manutencao do APK nao ligada."
    return APK.texto_tarefas().replace(APK.NOME, NOME)[:1950]


def texto_historico(limite=15):
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM uni_operacoes ORDER BY criado_em DESC LIMIT ?",
            (limite,))]
    linhas = [f"{NOME} — 📜 HISTÓRICO UNIFICADO"]
    if not rows:
        linhas.append("Nenhuma operação registrada ainda.")
    for r in rows:
        quando = time.strftime("%d/%m %H:%M", time.localtime(r["criado_em"]))
        linhas.append(f"• `{r['codigo']}` {quando} **{r['acao']}** "
                      f"[{r['servico']}] {r['detalhe'][:70]} → "
                      f"{r['resultado'][:50]}")
    return "\n".join(linhas)[:1950]


def componentes():
    def btn(label, custom, style=2):
        return {"type": 2, "style": style, "label": label,
                "custom_id": custom}
    return [
        {"type": 1, "components": [
            btn("📊 STATUS DE TUDO", "unif:status", 1),
            btn("🔌 CONECTE TUDO", "unif:conecte", 3),
            btn("🗺️ MAPA DOS SERVIÇOS", "unif:mapa"),
            btn("🔎 VARREDURA GERAL", "unif:varredura"),
            btn("🐞 BUGS ABERTOS", "unif:bugs")]},
        {"type": 1, "components": [
            btn("➕ REGISTRAR BUG", "unif:registrar-bug", 3),
            btn("✅ CORRIGIR BUG", "unif:corrigir", 3),
            btn("🔄 PEDIR ATUALIZAÇÃO", "unif:atualizacao", 1),
            btn("📥 TAREFAS", "unif:tarefas"),
            btn("📜 HISTÓRICO", "unif:historico")]},
        {"type": 1, "components": [
            btn("📱 APK / VERSÕES", "apkmanut:status"),
            btn("🛠️ BOT MANUTENÇÃO", "unif:bot-manutencao"),
            btn("👑 LARI", "lari:status"),
            btn("🟢 ATIVAR SISTEMA", "unif:sistema-ativar", 3),
            btn("🔴 DESATIVAR SISTEMA", "unif:sistema-desativar", 4)]},
        {"type": 1, "components": [
            btn("🧪 RODAR TESTADOR", "unif:testador-rodar", 3),
            btn("🧪 STATUS TESTADOR", "unif:testador-status"),
            btn("🧪 ROTAS DO TESTADOR", "unif:testador-historico"),
            btn("🩺 CORRETOR DOS BOTS", "corretor:status", 3)]},
    ]
