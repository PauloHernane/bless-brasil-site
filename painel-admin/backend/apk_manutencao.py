#!/usr/bin/env python3
"""MANUTENCAO DO APK - pasta privada do FUNDADOR no Discord.

Pedido do Paulo (2026-12-28): um local so, no Discord, somente ele,
para atualizar e corrigir bugs de varios sistemas sem precisar de
outra IA: APK, cidade, Discord, site, painel, loja Pix, jornal,
Bless News, musica, tickets, recrutamento, bate-ponto, IA e servidor.

Como funciona (honesto):
- Reune Bless Guardia (relatorio automatico de log, bugs sem
  duplicar, fila segura COR-.../ATT-...) e BOT MANUTENCAO
  (aprovar correcao e ligar/desligar sistemas) numa tela so.
- Registra bug de qualquer sistema, pede atualizacao, registra
  versao de teste do APK, confirma o teste na cidade, prepara a
  promocao e o rollback. Tudo com historico e auditoria.
- Seguranca: somente o FUNDADOR executa (trava no discord_painel).
  Codigo/APK nunca sobe sozinho: correcao aprovada gera build de
  teste, Paulo entra e anda na cidade, e so depois a versao e
  promovida. O backend nao guarda chave de assinatura nem compila
  APK; ele organiza a fila, o checklist e o update.json de promocao
  para publicar no GitHub oficial. Atualizacao da cidade so aplica
  com a cidade vazia, aviso de 30s no Discord e na cidade.
"""
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

NOME = "📱 MANUTENÇÃO DO APK"
BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
STATE.mkdir(parents=True, exist_ok=True)
DB_PATH = Path(os.environ.get("APK_MANUTENCAO_DB",
                              STATE / "apk_manutencao.db"))

# Ganchos ligados pelo discord_painel (evita import circular).
GUARDIA = None          # modulo manutencao_ia
BOT_MANUTENCAO = None   # modulo bot_manutencao
CONECTE = None          # () -> texto de status de todos os sistemas
AUDITAR = None          # (ator, acao, detalhe)
LOG_ADMIN = None        # (texto)

SISTEMAS = {
    "apk": "📱 APK BLESS BRASIL",
    "cidade": "🏙️ CIDADE / SERVIDOR SA-MP",
    "discord": "💬 DISCORD E BOT",
    "site": "🌐 SITE OFICIAL",
    "painel": "👑 PAINEL / BACKEND",
    "loja_pix": "🛒 LOJA PIX DIRETO",
    "jornal": "🗞️ JORNAL BLESS BRASIL",
    "bless_news": "📺 BLESS NEWS",
    "musica": "🎵 MÚSICA SPOTIFY",
    "tickets": "🎫 TICKETS",
    "recrutamento": "📝 RECRUTAMENTO",
    "bate_ponto": "🕐 BATE-PONTO",
    "ia": "🧠 IA / GUARDIÃ / BOT MANUTENÇÃO",
    "jogo_proprio": "🎮 BLESS BRASIL BRASÍLIA",
}
SEVERIDADES = {"baixa", "media", "alta", "critica"}
_lock = threading.Lock()


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS apk_versoes(
      codigo TEXT PRIMARY KEY, version_code INTEGER,
      version_name TEXT, url TEXT, sha256 TEXT, notas TEXT,
      status TEXT, criado_em INTEGER, atualizado_em INTEGER);
    CREATE TABLE IF NOT EXISTS apk_tarefas(
      codigo TEXT PRIMARY KEY, tipo TEXT, sistema TEXT,
      descricao TEXT, status TEXT, referencia TEXT,
      criado_por TEXT, criado_em INTEGER, atualizado_em INTEGER,
      resultado TEXT);
    CREATE TABLE IF NOT EXISTS apk_operacoes(
      codigo TEXT PRIMARY KEY, acao TEXT, detalhe TEXT,
      resultado TEXT, ator TEXT, criado_em INTEGER);
    """)
    agora = int(time.time())
    if not con.execute("SELECT 1 FROM apk_versoes LIMIT 1").fetchone():
        con.executemany(
            "INSERT INTO apk_versoes VALUES (?,?,?,?,?,?,?,?,?)",
            [("APK-120", 120, "build_1.1.5",
              "https://github.com/PauloHernane/bless-brasil-site/"
              "releases/download/1.1.5/bless.apk", "",
              "Versao oficial ligada no site e no update.json.",
              "oficial", agora, agora),
             ("APK-149", 149, "build_1.4.4", "", "",
              "Versao de teste: entrou ate o login e travou apos a "
              "senha; LOGIN FIX8 no servidor, falta reteste andando "
              "na cidade. Nao publicar antes da confirmacao.",
              "teste_aguardando_confirmacao", agora, agora)])
    return con


def _limpar(texto, limite=400):
    texto = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "[ip]",
                   str(texto or ""))
    return texto.strip()[:limite]


def _registrar(acao, detalhe, resultado, ator):
    codigo = "APKM-" + secrets.token_hex(3).upper()
    with _lock, db() as con:
        con.execute(
            "INSERT INTO apk_operacoes VALUES (?,?,?,?,?,?)",
            (codigo, acao, _limpar(detalhe, 300),
             _limpar(resultado, 300), str(ator)[:80],
             int(time.time())))
    if AUDITAR:
        AUDITAR(ator, f"apk_manutencao:{acao}", _limpar(detalhe, 200))
    if LOG_ADMIN:
        LOG_ADMIN(f"{NOME} `{codigo}` **{acao}** — "
                  f"{_limpar(detalhe, 200)} → {_limpar(resultado, 200)}"
                  f" (por {ator})")
    return codigo


def _tarefa(tipo, sistema, descricao, status, referencia, ator):
    codigo = "TAREFA-" + secrets.token_hex(3).upper()
    agora = int(time.time())
    with _lock, db() as con:
        con.execute(
            "INSERT INTO apk_tarefas VALUES (?,?,?,?,?,?,?,?,?,?)",
            (codigo, tipo, sistema, _limpar(descricao, 400), status,
             _limpar(referencia, 120), str(ator)[:80], agora, agora,
             ""))
    return codigo


def versoes():
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM apk_versoes ORDER BY version_code DESC")]


def tarefas_abertas(limite=20):
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM apk_tarefas WHERE status NOT IN"
            " ('concluida','cancelada') ORDER BY criado_em DESC"
            " LIMIT ?", (limite,))]


def _sistema(texto):
    sid = re.sub(r"[^a-z0-9]+", "_",
                 str(texto or "").strip().lower()).strip("_")
    aliases = {"servidor": "cidade", "jogo": "cidade",
               "bot": "discord", "loja": "loja_pix",
               "pix": "loja_pix", "news": "bless_news",
               "guardia": "ia", "brasilia": "jogo_proprio"}
    sid = aliases.get(sid, sid)
    if sid not in SISTEMAS:
        raise ValueError(
            "SISTEMA NÃO ENCONTRADO. Use um destes: "
            + ", ".join(SISTEMAS) + ".")
    return sid


def texto_sistemas():
    linhas = [f"{NOME} — ⚙️ SISTEMAS NESTA PASTA"]
    estados = {}
    if BOT_MANUTENCAO:
        try:
            estados = BOT_MANUTENCAO.sistemas()
        except Exception:
            estados = {}
    for sid, nome in SISTEMAS.items():
        estado = estados.get(sid)
        marca = ""
        if estado is not None:
            marca = " · 🟢 ligado" if estado["ativo"] else " · 🔴 desligado"
        linhas.append(f"• **{nome}** — id `{sid}`{marca}")
    linhas.append("Para ligar/desligar sistema com problema, use o "
                  "BOT MANUTENÇÃO na barra de comandos admin.")
    return "\n".join(linhas)[:1900]


def texto_status():
    linhas = [f"{NOME} — 🔐 SOMENTE O FUNDADOR",
              "Atualizar, corrigir bugs e acompanhar vários "
              "sistemas num lugar só, sem outra IA."]
    for v in versoes()[:4]:
        linhas.append(
            f"📱 **{v['version_code']} / {v['version_name']}** "
            f"(`{v['codigo']}`) — {v['status'].replace('_', ' ')}")
    if GUARDIA:
        linhas.append(
            f"🐞 Bugs abertos: **{len(GUARDIA.bugs_abertos(100))}** · "
            f"correções na fila: "
            f"**{len(GUARDIA.correcoes_abertas(100))}** · "
            f"atualizações na fila: **{len(GUARDIA.fila())}**")
    linhas.append(f"📥 Tarefas abertas: **{len(tarefas_abertas(100))}**")
    linhas.append(
        "🔒 Regra: código/APK nunca sobe sozinho. Aprova → build de "
        "teste → Paulo entra e anda na cidade → só então promove. "
        "Cidade só atualiza vazia, com aviso de 30s.")
    return "\n".join(linhas)[:1900]


def componentes():
    return [
        {"type": 1, "components": [
            {"type": 2, "style": 1, "label": "📊 STATUS APK",
             "custom_id": "apkmanut:status"},
            {"type": 2, "style": 2, "label": "🔎 VARREDURA GERAL",
             "custom_id": "apkmanut:varredura"},
            {"type": 2, "style": 2, "label": "🐞 BUGS ABERTOS",
             "custom_id": "apkmanut:bugs"},
            {"type": 2, "style": 2, "label": "🛠️ CORREÇÕES NA FILA",
             "custom_id": "apkmanut:correcoes"},
            {"type": 2, "style": 1, "label": "📋 COLAR LOG DO APK",
             "custom_id": "apkmanut:log"}]},
        {"type": 1, "components": [
            {"type": 2, "style": 3, "label": "➕ REGISTRAR BUG",
             "custom_id": "apkmanut:registrar-bug"},
            {"type": 2, "style": 3, "label": "✅ CORRIGIR BUG",
             "custom_id": "apkmanut:corrigir"},
            {"type": 2, "style": 1, "label": "🔄 PEDIR ATUALIZAÇÃO",
             "custom_id": "apkmanut:atualizacao"},
            {"type": 2, "style": 2, "label": "📥 TAREFAS",
             "custom_id": "apkmanut:tarefas"},
            {"type": 2, "style": 2, "label": "📜 HISTÓRICO",
             "custom_id": "apkmanut:historico"}]},
        {"type": 1, "components": [
            {"type": 2, "style": 2, "label": "⚙️ SISTEMAS",
             "custom_id": "apkmanut:sistemas"},
            {"type": 2, "style": 2, "label": "🧪 REGISTRAR VERSÃO TESTE",
             "custom_id": "apkmanut:versao-teste"},
            {"type": 2, "style": 3, "label": "🏙️ CONFIRMAR TESTE",
             "custom_id": "apkmanut:confirmar-teste"},
            {"type": 2, "style": 3, "label": "🚀 PROMOVER VERSÃO",
             "custom_id": "apkmanut:promover"},
            {"type": 2, "style": 4, "label": "↩️ ROLLBACK",
             "custom_id": "apkmanut:rollback"}]},
    ]


def varredura_geral(ator):
    if not GUARDIA:
        raise ValueError("Bless Guardiã não ligada.")
    r = GUARDIA.varredura()
    codigo = _registrar("varredura_geral", r["resumo"],
                        "relatorio gerado", ator)
    texto = f"`{codigo}` 🔎 {r['resumo']}\n\n" + \
        GUARDIA.texto_relatorio_geral()
    if CONECTE:
        try:
            texto += "\n\n" + CONECTE()
        except Exception:
            pass
    return texto[:1900]


def relatorio_log(texto, ator):
    if not GUARDIA:
        raise ValueError("Bless Guardiã não ligada.")
    if len(str(texto or "").strip()) < 40:
        raise ValueError("Cole o LOG DE ENTRADA completo do APK.")
    r = GUARDIA.gerar_relatorio_entrada(texto, origem="apk")
    tarefa = _tarefa("correcao_apk", "apk", r["relatorio"]["titulo"],
                     "aguardando_aprovacao_fundador",
                     r["correcao"]["codigo"], ator)
    _registrar("relatorio_log", r["relatorio"]["codigo"],
               r["correcao"]["codigo"], ator)
    return (GUARDIA.texto_relatorio_entrada(r)
            + f"\n📥 Tarefa nesta pasta: `{tarefa}`.")[:1900]


def registrar_bug(sistema, titulo, detalhe, severidade, ator):
    if not GUARDIA:
        raise ValueError("Bless Guardiã não ligada.")
    sid = _sistema(sistema)
    titulo = _limpar(titulo, 160)
    if len(titulo) < 5:
        raise ValueError("Descreva o bug em poucas palavras.")
    sev = str(severidade or "media").strip().lower()
    if sev not in SEVERIDADES:
        sev = "media"
    bug, novo = GUARDIA.registrar_bug(
        sid, titulo, _limpar(detalhe), sev, SISTEMAS[sid])
    tarefa = _tarefa("bug", sid, titulo,
                     "aguardando_correcao", bug["codigo"], ator)
    codigo = _registrar("registrar_bug", f"{sid}: {titulo}",
                        bug["codigo"], ator)
    return (f"`{codigo}` 🐞 Bug `{bug['codigo']}` "
            f"{'registrado' if novo else 'já existia (somou ocorrência)'}"
            f" em **{SISTEMAS[sid]}** [{sev.upper()}].\n"
            f"📥 Tarefa: `{tarefa}`. Depois da varredura, aprove a "
            "correção em CORRIGIR BUG: só Aprovar ou Não aprovar.")


def corrigir_bug(codigo_cor, ator):
    if BOT_MANUTENCAO:
        resultado = BOT_MANUTENCAO.corrigir_bug(
            str(codigo_cor or "").strip().upper(), ator)
    elif GUARDIA:
        cor = GUARDIA.aprovar_correcao(codigo_cor, ator)
        if not cor:
            raise ValueError("Correção não encontrada. Veja "
                             "CORREÇÕES NA FILA e toque em Aprovar ou Não aprovar.")
        att = GUARDIA.enfileirar_atualizacao(
            f"Correcao {cor['codigo']}: {cor['descricao'][:120]}", ator)
        resultado = (f"🛠️ Correção `{cor['codigo']}` aprovada e "
                     f"atualização `{att}` na fila segura.")
    else:
        raise ValueError("Bless Guardiã não ligada.")
    tarefa = _tarefa("correcao", "apk",
                     f"Corrigir {str(codigo_cor).upper()}",
                     "aprovada_aguardando_build_ou_cidade_vazia",
                     str(codigo_cor).upper(), ator)
    _registrar("corrigir_bug", str(codigo_cor).upper(), tarefa, ator)
    return resultado + f"\n📥 Tarefa nesta pasta: `{tarefa}`."


def pedir_atualizacao(sistema, descricao, ator):
    sid = _sistema(sistema)
    descricao = _limpar(descricao)
    if len(descricao) < 5:
        raise ValueError("Descreva o que a atualização deve mudar.")
    referencia = ""
    if sid in ("apk", "cidade") and GUARDIA:
        referencia = GUARDIA.enfileirar_atualizacao(
            f"{SISTEMAS[sid]}: {descricao[:180]}", ator)
    status = ("aguardando_build_teste" if sid == "apk"
              else "aguardando_cidade_vazia" if sid == "cidade"
              else "aguardando_execucao")
    tarefa = _tarefa("atualizacao", sid, descricao, status,
                     referencia, ator)
    codigo = _registrar("pedir_atualizacao",
                        f"{sid}: {descricao}", tarefa, ator)
    extra = ""
    if sid == "apk":
        extra = ("\n🧪 Próximo passo: gerar build de teste, "
                 "registrar em REGISTRAR VERSÃO TESTE e só promover "
                 "depois de entrar e andar na cidade.")
    elif sid == "cidade":
        extra = (f"\n🔄 Fila segura `{referencia}`: aplica sozinha "
                 "com a cidade vazia, aviso de 30s no Discord e na "
                 "cidade.")
    return (f"`{codigo}` 🔄 Atualização pedida em "
            f"**{SISTEMAS[sid]}**.\n📥 Tarefa: `{tarefa}` — "
            f"{status.replace('_', ' ')}.{extra}")


def registrar_versao_teste(version_code, version_name, url, sha256,
                           notas, ator):
    try:
        code = int(str(version_code).strip())
    except ValueError:
        raise ValueError("VersionCode deve ser número (ex.: 150).")
    name = _limpar(version_name, 40)
    if code <= 0 or len(name) < 3:
        raise ValueError("Informe versionCode e versionName válidos.")
    url = str(url or "").strip()
    if url and not url.startswith(
            "https://github.com/PauloHernane/bless-brasil-site/"):
        raise ValueError("Link do APK de teste só do GitHub oficial "
                         "PauloHernane/bless-brasil-site.")
    sha = str(sha256 or "").strip().lower()
    if sha and not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("SHA-256 inválido (64 letras/números) ou "
                         "deixe em branco.")
    codigo = f"APK-{code}"
    agora = int(time.time())
    with _lock, db() as con:
        con.execute(
            "INSERT INTO apk_versoes VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(codigo) DO UPDATE SET "
            "version_name=excluded.version_name,url=excluded.url,"
            "sha256=excluded.sha256,notas=excluded.notas,"
            "status=excluded.status,atualizado_em=excluded.atualizado_em",
            (codigo, code, name, url, sha, _limpar(notas),
             "teste_aguardando_confirmacao", agora, agora))
    tarefa = _tarefa("teste_apk", "apk",
                     f"Testar {code} / {name} andando na cidade",
                     "aguardando_teste_paulo", codigo, ator)
    _registrar("registrar_versao_teste", f"{code} {name}",
               tarefa, ator)
    return (f"🧪 Versão de teste `{codigo}` **{code} / {name}** "
            "registrada. Instale por cima, sem desinstalar, entre e "
            "ande na cidade. Depois use CONFIRMAR TESTE.\n"
            f"📥 Tarefa: `{tarefa}`.")


def _versao(texto):
    t = str(texto or "").strip().upper()
    if t.isdigit():
        t = "APK-" + t
    with db() as con:
        row = con.execute(
            "SELECT * FROM apk_versoes WHERE codigo=?",
            (t,)).fetchone()
    if not row:
        raise ValueError("Versão não encontrada. Use o código "
                         "APK-... ou o número (ex.: 149).")
    return dict(row)


def confirmar_teste(codigo_versao, entrou, ator):
    v = _versao(codigo_versao)
    sim = str(entrou or "").strip().upper() in ("SIM", "S", "ENTREI")
    status = ("teste_confirmado_pronta_promover" if sim
              else "teste_reprovado")
    with _lock, db() as con:
        con.execute(
            "UPDATE apk_versoes SET status=?, atualizado_em=? "
            "WHERE codigo=?", (status, int(time.time()), v["codigo"]))
        con.execute(
            "UPDATE apk_tarefas SET status=?, atualizado_em=?,"
            "resultado=? WHERE referencia=? AND tipo='teste_apk'",
            ("concluida" if sim else "aguardando_correcao",
             int(time.time()),
             "Paulo entrou e andou na cidade" if sim
             else "Paulo nao conseguiu entrar/andar",
             v["codigo"]))
    _registrar("confirmar_teste", v["codigo"], status, ator)
    if sim:
        return (f"🏙️ Teste confirmado: **{v['version_code']} / "
                f"{v['version_name']}** entrou e andou na cidade. "
                "Agora pode PROMOVER VERSÃO.")
    return (f"⚠️ Teste reprovado: **{v['version_code']} / "
            f"{v['version_name']}** não promove. Cole o log em "
            "COLAR LOG DO APK para gerar a correção.")


def promover(codigo_versao, ator):
    v = _versao(codigo_versao)
    if v["status"] != "teste_confirmado_pronta_promover":
        raise ValueError(
            "NÃO PROMOVIDO: primeiro confirme em CONFIRMAR TESTE "
            "que entrou e andou na cidade com esta versão.")
    if not v["url"]:
        raise ValueError(
            "NÃO PROMOVIDO: registre o link oficial do APK desta "
            "versão em REGISTRAR VERSÃO TESTE (Release do GitHub).")
    update = {
        "app": "Bless Brasil Roleplay",
        "versionCode": v["version_code"],
        "versionName": v["version_name"],
        "apkUrl": v["url"],
        "apkSha256": v["sha256"],
        "mandatory": True,
        "notes": _limpar(v["notas"], 300) or
        "Atualizacao Bless Brasil: instala por cima, sem perder o cache.",
    }
    tarefa = _tarefa("promocao_apk", "apk",
                     f"Publicar update.json {v['version_code']}",
                     "aguardando_publicacao_github", v["codigo"], ator)
    with _lock, db() as con:
        con.execute(
            "UPDATE apk_versoes SET status='promocao_preparada',"
            "atualizado_em=? WHERE codigo=?",
            (int(time.time()), v["codigo"]))
    _registrar("promover_preparar", v["codigo"], tarefa, ator)
    return ("🚀 Promoção preparada para **"
            f"{v['version_code']} / {v['version_name']}**.\n"
            f"📥 Tarefa: `{tarefa}`.\n"
            "Publique este `update.json` no GitHub oficial (o asset "
            "da Release precisa ser exatamente `bless.apk`):\n"
            "```json\n" + json.dumps(update, ensure_ascii=False,
                                     indent=2)[:1200] + "\n```")[:1900]


def rollback(codigo_versao, motivo, ator):
    v = _versao(codigo_versao)
    motivo = _limpar(motivo) or "rollback pedido pelo fundador"
    referencia = ""
    if GUARDIA:
        referencia = GUARDIA.enfileirar_atualizacao(
            f"Rollback APK {v['version_code']}: {motivo[:140]}", ator)
    with _lock, db() as con:
        con.execute(
            "UPDATE apk_versoes SET status='rollback_pedido',"
            "atualizado_em=? WHERE codigo=?",
            (int(time.time()), v["codigo"]))
    tarefa = _tarefa("rollback_apk", "apk",
                     f"Voltar da versao {v['version_code']}: {motivo}",
                     "aguardando_publicacao_github", referencia, ator)
    codigo = _registrar("rollback", v["codigo"], tarefa, ator)
    return (f"`{codigo}` ↩️ Rollback pedido da versão "
            f"**{v['version_code']} / {v['version_name']}**.\n"
            "A versão oficial anterior continua sendo a referência "
            "segura; republicar o `update.json` dela no GitHub "
            f"oficial fecha a tarefa `{tarefa}`.")


def texto_tarefas():
    tarefas = tarefas_abertas()
    if not tarefas:
        return f"{NOME} — ✅ nenhuma tarefa aberta."
    linhas = [f"{NOME} — 📥 TAREFAS ABERTAS ({len(tarefas)})"]
    for t in tarefas:
        linhas.append(
            f"• `{t['codigo']}` [{SISTEMAS.get(t['sistema'], t['sistema'])}] "
            f"{t['descricao'][:90]} — {t['status'].replace('_', ' ')}"
            + (f" · `{t['referencia']}`" if t["referencia"] else ""))
    return "\n".join(linhas)[:1900]


def texto_historico(limite=15):
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM apk_operacoes ORDER BY criado_em DESC"
            " LIMIT ?", (limite,))]
    if not rows:
        return f"{NOME} — nenhuma operação registrada ainda."
    linhas = [f"{NOME} — 📜 HISTÓRICO"]
    for r in rows:
        quando = time.strftime("%d/%m %H:%M",
                               time.localtime(r["criado_em"]))
        linhas.append(f"• `{r['codigo']}` {quando} **{r['acao']}** "
                      f"{r['detalhe'][:80]} → {r['resultado'][:60]}")
    return "\n".join(linhas)[:1900]
