#!/usr/bin/env python3
"""Aprovacoes genericas por cargo — Bless Brasil (Discord).

Pedido do Paulo (2026-12-31): todo canal de lider/admin por cargo deve
ter sistema de aprovar/reprovar, mas antes o assunto deve ser explicado
a quem for aprovar, com detalhes e botoes funcionando.

Regras tiradas dos documentos do site/Discord (fonte de verdade):
- instrucoes-da-equipe: cada um so age sobre quem esta abaixo do cargo;
  na duvida sobe para o cargo acima; publicacao/pagamento/exclusao e
  cargo alto/lider/streamer sao decisao do fundador.
- recrutamento (site + docs): botoes com protocolo, historico no mesmo
  codigo, nada de cargo automatico sem conferencia do Paulo.
- sala de comando: ordens sensiveis so do Paulo; solicitacao registrada
  com codigo e decidida por quem tem o cargo.

Este modulo NAO publica sozinho: quem integra chama criar_assunto() +
publicar() no canal do cargo, e registra o efeito real por tipo com
registrar_efeito(). A decisao so vale de quem tem um dos cargos
decisores do assunto (ou do Paulo/dono). Permissao ADMINISTRATOR do
Discord NAO substitui o cargo, para lider de uma org nao decidir na
outra. Banco em PAINEL_STATE_DIR/aprovacoes.db (entra no backup da
persistencia, igual recrutamento.db).
"""
import json
import os
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "1571870753819730053")
PAPEL_PAREDE = ("https://paulohernane.github.io/bless-brasil-site/"
                "fotos/capa-servidor-1.jpg")
PREFIXO = "bbr_aprovacao_"
# Piloto aprovado pelo Paulo (2026-12-31): um unico assunto de teste,
# sem efeito real, no canal privado dele (categoria MUSE do Discord
# principal). Criado/publicado pelo backend na subida, uma vez so;
# expansao para administracao alta/lideres so apos o piloto aprovado.
PILOTO_CANAL_ID = os.environ.get(
    "APROVACOES_PILOTO_CANAL_ID", "1587450720288903290")
PILOTO_GUILD_ID = os.environ.get(
    "APROVACOES_PILOTO_GUILD_ID", "1585410202503741553")
ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_trava = threading.Lock()
_trava_piloto = threading.Lock()
_EFEITOS = {}


class ErroAprovacao(Exception):
    def __init__(self, mensagem, status=400):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.status = status


def _db_path():
    return Path(os.environ.get("APROVACOES_DB", STATE / "aprovacoes.db"))


def _agora():
    return int(time.time())


def _con():
    caminho = _db_path()
    caminho.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(caminho, timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS aprovacoes_assuntos(
        codigo TEXT PRIMARY KEY,
        tipo TEXT NOT NULL,
        titulo TEXT NOT NULL,
        solicitante_id TEXT NOT NULL DEFAULT '',
        solicitante_nome TEXT NOT NULL DEFAULT '',
        guild_id TEXT NOT NULL DEFAULT '',
        canal_id TEXT NOT NULL,
        canal_historico_id TEXT NOT NULL DEFAULT '',
        mensagem_id TEXT NOT NULL DEFAULT '',
        cargos_decisores_json TEXT NOT NULL DEFAULT '[]',
        cargos_nomes TEXT NOT NULL DEFAULT '',
        descricao TEXT NOT NULL,
        contexto TEXT NOT NULL,
        impacto_aprovar TEXT NOT NULL,
        impacto_reprovar TEXT NOT NULL,
        efeito_ref TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pendente',
        criado_em INTEGER NOT NULL,
        expira_em INTEGER,
        decidido_por_id TEXT NOT NULL DEFAULT '',
        decidido_por_nome TEXT NOT NULL DEFAULT '',
        decidido_em INTEGER,
        motivo TEXT NOT NULL DEFAULT '',
        ideia_melhoria TEXT NOT NULL DEFAULT '');
    CREATE INDEX IF NOT EXISTS idx_aprovacoes_status
        ON aprovacoes_assuntos(status, canal_id, criado_em DESC);
    CREATE TABLE IF NOT EXISTS aprovacoes_historico(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        codigo TEXT NOT NULL,
        evento TEXT NOT NULL,
        ator_id TEXT NOT NULL DEFAULT '',
        ator_nome TEXT NOT NULL DEFAULT '',
        detalhe TEXT NOT NULL DEFAULT '',
        criado_em INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_aprovacoes_hist
        ON aprovacoes_historico(codigo, criado_em, id);
    """)
    cols = {r[1] for r in con.execute(
        "PRAGMA table_info(aprovacoes_assuntos)")}
    if "ideia_melhoria" not in cols:
        con.execute("ALTER TABLE aprovacoes_assuntos ADD COLUMN "
                    "ideia_melhoria TEXT NOT NULL DEFAULT ''")
        con.commit()
    return con


def _texto(valor, campo, minimo, maximo):
    valor = str(valor or "").strip()
    if len(valor) < minimo:
        raise ErroAprovacao(
            f"{campo} precisa de pelo menos {minimo} caracteres: "
            "quem aprova precisa entender o assunto antes de decidir")
    return valor[:maximo]


def _publico(row):
    dados = dict(row)
    dados["cargos_decisores"] = json.loads(
        dados.pop("cargos_decisores_json") or "[]")
    return dados


def _historico(con, codigo, evento, ator_id="", ator_nome="", detalhe=""):
    con.execute(
        "INSERT INTO aprovacoes_historico"
        "(codigo,evento,ator_id,ator_nome,detalhe,criado_em) "
        "VALUES(?,?,?,?,?,?)",
        (codigo, evento, str(ator_id or ""), str(ator_nome or "")[:80],
         str(detalhe or "")[:500], _agora()))


def registrar_efeito(tipo, funcao):
    """Liga o efeito real de aprovar/reprovar um tipo de assunto.

    funcao(assunto_dict) -> str (resumo do que foi executado).
    Sem efeito registrado, a decisao fica registrada e o historico
    avisa que a execucao e manual — nunca finge que executou.
    """
    _EFEITOS[str(tipo).strip()] = funcao


def criar_assunto(tipo, titulo, canal_id, descricao, contexto,
                  impacto_aprovar, impacto_reprovar,
                  solicitante_id="", solicitante_nome="", guild_id="",
                  cargos_decisores=None, cargos_nomes="",
                  canal_historico_id="", prazo_horas=72, efeito_ref="",
                  ideia_melhoria="", codigo_forcado=""):
    """Cria o assunto explicado. Sem explicacao completa, nao cria."""
    tipo = _texto(tipo, "tipo", 2, 60)
    titulo = _texto(titulo, "titulo", 5, 120)
    descricao = _texto(descricao, "descricao do assunto", 30, 1500)
    contexto = _texto(contexto, "contexto", 20, 1000)
    impacto_aprovar = _texto(impacto_aprovar, "impacto de aprovar", 15, 800)
    impacto_reprovar = _texto(
        impacto_reprovar, "impacto de reprovar", 15, 800)
    ideia_melhoria = str(ideia_melhoria or "").strip()[:1000]
    canal_id = str(canal_id or "").strip()
    if not canal_id.isdigit():
        raise ErroAprovacao("canal_id invalido")
    cargos = [str(c).strip() for c in (cargos_decisores or [])
              if str(c).strip().isdigit()]
    agora = _agora()
    expira = agora + int(prazo_horas) * 3600 if prazo_horas else None
    with _trava, _con() as con:
        for _ in range(20):
            codigo = (str(codigo_forcado).strip().upper()
                      or "APR-" + "".join(
                          secrets.choice(ALFABETO) for _ in range(6)))
            existe = con.execute(
                "SELECT 1 FROM aprovacoes_assuntos WHERE codigo=?",
                (codigo,)).fetchone()
            if not existe:
                break
        con.execute(
            "INSERT INTO aprovacoes_assuntos(codigo,tipo,titulo,"
            "solicitante_id,solicitante_nome,guild_id,canal_id,"
            "canal_historico_id,cargos_decisores_json,cargos_nomes,"
            "descricao,contexto,impacto_aprovar,impacto_reprovar,"
            "efeito_ref,criado_em,expira_em,ideia_melhoria) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (codigo, tipo, titulo, str(solicitante_id or ""),
             str(solicitante_nome or "")[:80], str(guild_id or ""),
             canal_id, str(canal_historico_id or ""),
             json.dumps(cargos), str(cargos_nomes or "")[:200],
             descricao, contexto, impacto_aprovar, impacto_reprovar,
             str(efeito_ref or "")[:200], agora, expira,
             ideia_melhoria))
        _historico(con, codigo, "criado", solicitante_id,
                   solicitante_nome, titulo)
        con.commit()
        row = con.execute(
            "SELECT * FROM aprovacoes_assuntos WHERE codigo=?",
            (codigo,)).fetchone()
    return _publico(row)


def buscar(codigo):
    codigo = str(codigo or "").strip().upper()
    with _con() as con:
        row = con.execute(
            "SELECT * FROM aprovacoes_assuntos WHERE codigo=?",
            (codigo,)).fetchone()
    if not row:
        raise ErroAprovacao("assunto nao encontrado: confira o codigo "
                            "APR-XXXXXX", 404)
    return _publico(row)


def pendentes(canal_id=None, limite=50):
    with _con() as con:
        if canal_id:
            rows = con.execute(
                "SELECT * FROM aprovacoes_assuntos WHERE status='pendente' "
                "AND canal_id=? ORDER BY criado_em LIMIT ?",
                (str(canal_id), int(limite))).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM aprovacoes_assuntos WHERE status='pendente' "
                "ORDER BY criado_em LIMIT ?", (int(limite),)).fetchall()
    return [_publico(r) for r in rows]


def historico(codigo):
    assunto = buscar(codigo)
    with _con() as con:
        eventos = con.execute(
            "SELECT evento,ator_id,ator_nome,detalhe,criado_em "
            "FROM aprovacoes_historico WHERE codigo=? "
            "ORDER BY criado_em,id", (assunto["codigo"],)).fetchall()
    return {"assunto": assunto, "historico": [dict(e) for e in eventos]}


def _quando(ts):
    if not ts:
        return "sem prazo"
    return f"<t:{int(ts)}:f> (<t:{int(ts)}:R>)"


def payload_mensagem(assunto):
    """Embed explicativo completo + botoes. Apos decidir, botoes travam."""
    codigo = assunto["codigo"]
    status = assunto["status"]
    decidido = status != "pendente"
    cores = {"pendente": 0xD4AF37, "aprovado": 0x22C55E,
             "reprovado": 0xEF4444, "expirado": 0x6B7280}
    quem_pediu = (f"<@{assunto['solicitante_id']}>"
                  if assunto.get("solicitante_id")
                  else assunto.get("solicitante_nome") or "sistema")
    quem_decide = assunto.get("cargos_nomes") or (
        ", ".join(f"<@&{c}>" for c in assunto.get("cargos_decisores") or [])
        or "somente o Paulo")
    campos = [
        {"name": "📋 O que é o assunto", "value": assunto["descricao"][:1024]},
        {"name": "👤 Quem pediu", "value": quem_pediu, "inline": True},
        {"name": "🏷️ Tipo / protocolo",
         "value": f"{assunto['tipo']} · `{codigo}`", "inline": True},
        {"name": "📍 Relato da situação",
         "value": assunto["contexto"][:1024]},
        {"name": "💡 Ideia de melhoria",
         "value": (assunto.get("ideia_melhoria")
                   or "Melhorar o assunto acima do jeito "
                      "explicado, sem mudar mais nada.")[:1024]},
        {"name": "✅ Se APROVAR, acontece isto",
         "value": assunto["impacto_aprovar"][:1024]},
        {"name": "❌ Se NÃO APROVAR, acontece isto",
         "value": assunto["impacto_reprovar"][:1024]},
        {"name": "🎖️ Quem pode decidir", "value": quem_decide[:1024],
         "inline": True},
        {"name": "⏰ Prazo", "value": _quando(assunto.get("expira_em")),
         "inline": True},
        {"name": "📌 Status", "value": status.upper(), "inline": True},
    ]
    if decidido and assunto.get("decidido_por_nome"):
        campos.append({
            "name": "⚖️ Decisão",
            "value": (f"{status.upper()} por "
                      f"{assunto['decidido_por_nome']} em "
                      f"{_quando(assunto.get('decidido_em'))}"
                      + (f"\nMotivo: {assunto['motivo']}"
                         if assunto.get("motivo") else ""))[:1024]})
    embed = {
        "title": f"⚖️ Aprovação necessária — {assunto['titulo']}"[:256],
        "description": ("Leia a explicação completa antes de decidir. "
                        "Decisão em um clique: só tocar em Aprovar ou "
                        "Não aprovar, sem formulário e sem digitar "
                        "código. Só quem tem o cargo indicado consegue "
                        "decidir; fica registrado no histórico quem "
                        "decidiu."),
        "color": cores.get(status, 0xD4AF37),
        "fields": campos,
        "image": {"url": PAPEL_PAREDE},
        "footer": {"text": "Bless Brasil • Aprovações por cargo"},
    }
    botoes = [
        {"type": 2, "style": 3, "label": "✅ Aprovar",
         "custom_id": f"{PREFIXO}aprovar:{codigo}", "disabled": decidido},
        {"type": 2, "style": 4, "label": "❌ Não aprovar",
         "custom_id": f"{PREFIXO}reprovar:{codigo}", "disabled": decidido},
    ]
    payload = {"embeds": [embed],
               "components": [{"type": 1, "components": botoes}],
               "allowed_mentions": {"parse": []}}
    so_paulo = not (assunto.get("cargos_decisores") or [])
    if not decidido and (so_paulo or assunto.get("tipo") in
                         ("manutencao_apk_teste",
                          "regra_permanente_teste")):
        # Marca o Paulo: nos assuntos dele, nada executa sem o
        # clique dele (regra permanente, 2027-01-01).
        payload["content"] = (
            f"<@{OWNER_ID}> ⚖️ **Preciso da sua aprovação** — "
            "relato da situação e ideia de melhoria abaixo, em "
            "português. É só tocar em **Aprovar** ou "
            "**Não aprovar**, sem formulário.")
        payload["allowed_mentions"] = {"users": [str(OWNER_ID)]}
    return payload


def _rest_padrao(metodo, caminho, corpo=None):
    bruto = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not bruto:
        raise ErroAprovacao("sem DISCORD_BOT_TOKEN no backend", 503)
    # No Render o valor pode ja vir com o prefixo "Bot " (padrao dos
    # outros modulos); nao duplicar, senao o Discord responde 401.
    token = bruto if bruto.lower().startswith("bot ") else "Bot " + bruto
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(
        f"https://discord.com/api/v10{caminho}", data=dados, method=metodo)
    req.add_header("Authorization", token)
    req.add_header("User-Agent", "BlessBrasilPainel/1.0")
    if dados:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        # So o codigo HTTP (sem corpo nem credencial) para diagnostico.
        raise ErroAprovacao(f"Discord HTTP {exc.code}", exc.code)


def publicar(codigo, rest=None):
    """Posta o assunto explicado no canal do cargo e guarda a mensagem."""
    rest = rest or _rest_padrao
    assunto = buscar(codigo)
    if assunto["status"] != "pendente":
        raise ErroAprovacao(f"assunto ja esta {assunto['status']}", 409)
    try:
        mensagem = rest("POST", f"/channels/{assunto['canal_id']}/messages",
                        payload_mensagem(assunto))
    except ErroAprovacao as exc:
        if exc.status != 403:
            raise
        # Sem permissao de embed no canal: mesmo assunto explicado em
        # texto, com os mesmos botoes funcionando.
        texto = (
            f"⚖️ **Aprovação necessária — {assunto['titulo']}**\n"
            f"📋 O que é: {assunto['descricao']}\n"
            f"🧭 Contexto: {assunto['contexto']}\n"
            f"✅ Se APROVAR: {assunto['impacto_aprovar']}\n"
            f"❌ Se NÃO APROVAR: {assunto['impacto_reprovar']}\n"
            f"🎖️ Quem pode decidir: "
            f"{assunto.get('cargos_nomes') or 'somente o Paulo'} · "
            f"protocolo `{assunto['codigo']}` · prazo "
            f"{_quando(assunto.get('expira_em'))}")
        mensagem = rest(
            "POST", f"/channels/{assunto['canal_id']}/messages",
            {"content": texto[:1950],
             "components": payload_mensagem(assunto)["components"],
             "allowed_mentions": {"parse": []}})
    with _trava, _con() as con:
        con.execute(
            "UPDATE aprovacoes_assuntos SET mensagem_id=? WHERE codigo=?",
            (str(mensagem.get("id", "")), assunto["codigo"]))
        _historico(con, assunto["codigo"], "publicado", "", "sistema",
                   f"canal {assunto['canal_id']}")
        con.commit()
    return buscar(assunto["codigo"])


def pode_decidir(assunto, interacao):
    """So Paulo ou quem tem um dos cargos decisores do assunto."""
    user = ((interacao.get("member") or {}).get("user")
            or interacao.get("user") or {})
    if str(user.get("id", "")) == OWNER_ID:
        return True
    cargos = set(str(c) for c in
                 ((interacao.get("member") or {}).get("roles") or []))
    return bool(cargos & set(assunto.get("cargos_decisores") or []))


def decidir(codigo, aprovar, ator_id, ator_nome, motivo=""):
    """Decide uma unica vez; segunda decisao e recusada (409)."""
    codigo = str(codigo or "").strip().upper()
    motivo = str(motivo or "").strip()[:500]
    agora = _agora()
    with _trava, _con() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT * FROM aprovacoes_assuntos WHERE codigo=?",
            (codigo,)).fetchone()
        if not row:
            raise ErroAprovacao("assunto nao encontrado", 404)
        if row["status"] != "pendente":
            raise ErroAprovacao(
                f"assunto ja foi decidido: {row['status']} por "
                f"{row['decidido_por_nome'] or 'sistema'}", 409)
        if row["expira_em"] and agora > row["expira_em"]:
            con.execute(
                "UPDATE aprovacoes_assuntos SET status='expirado' "
                "WHERE codigo=?", (codigo,))
            _historico(con, codigo, "expirado", ator_id, ator_nome,
                       "prazo vencido antes da decisao")
            con.commit()
            raise ErroAprovacao(
                "prazo vencido: assunto expirado, crie um novo se ainda "
                "precisar decidir", 409)
        status = "aprovado" if aprovar else "reprovado"
        cur = con.execute(
            "UPDATE aprovacoes_assuntos SET status=?,decidido_por_id=?,"
            "decidido_por_nome=?,decidido_em=?,motivo=? "
            "WHERE codigo=? AND status='pendente'",
            (status, str(ator_id or ""), str(ator_nome or "")[:80],
             agora, motivo, codigo))
        if not cur.rowcount:
            raise ErroAprovacao("assunto ja foi decidido", 409)
        _historico(con, codigo, status, ator_id, ator_nome, motivo)
        con.commit()
        row = con.execute(
            "SELECT * FROM aprovacoes_assuntos WHERE codigo=?",
            (codigo,)).fetchone()
    return _publico(row)


def _registrar_evento(codigo, evento, detalhe):
    with _trava, _con() as con:
        _historico(con, codigo, evento, "", "sistema", detalhe)
        con.commit()


def _executar_efeito(assunto):
    funcao = _EFEITOS.get(assunto["tipo"])
    if not funcao:
        _registrar_evento(
            assunto["codigo"], "efeito_manual",
            "sem efeito automatico registrado para o tipo "
            f"{assunto['tipo']}; execucao manual de quem aprovou")
        return "execução manual (sem efeito automático ligado)"
    try:
        resumo = str(funcao(assunto) or "efeito executado")[:500]
        _registrar_evento(assunto["codigo"], "efeito_executado", resumo)
        return resumo
    except Exception as exc:
        _registrar_evento(assunto["codigo"], "efeito_falhou",
                          f"{type(exc).__name__}: {exc}")
        return "⚠️ decisão registrada, mas o efeito automático falhou; " \
               "foi gravado no histórico para correção manual"


def _avisar_solicitante(assunto, rest):
    user_id = assunto.get("solicitante_id")
    if not user_id:
        return None  # sem solicitante no Discord: nada a avisar
    aprovado = assunto["status"] == "aprovado"
    texto = (f"{'✅' if aprovado else '❌'} Seu assunto "
             f"**{assunto['titulo']}** (`{assunto['codigo']}`) foi "
             f"**{assunto['status']}** por "
             f"{assunto['decidido_por_nome']}.")
    if assunto.get("motivo"):
        texto += f"\nMotivo: {assunto['motivo']}"
    try:
        canal = rest("POST", "/users/@me/channels",
                     {"recipient_id": str(user_id)})
        rest("POST", f"/channels/{canal['id']}/messages",
             {"content": texto, "allowed_mentions": {"parse": []}})
        return True
    except Exception:
        return False


def _gravar_historico_canal(assunto, rest):
    canal_id = assunto.get("canal_historico_id")
    if not canal_id:
        return False
    try:
        rest("POST", f"/channels/{canal_id}/messages",
             payload_mensagem(assunto))
        return True
    except Exception:
        return False


def _resposta(texto):
    return {"type": 4, "data": {"content": texto[:1900], "flags": 64}}


def _decidir_e_responder(codigo, aprovar, user, nome, motivo, rest):
    """Um clique decide: sem formulario, sem codigo, sem CONFIRMAR.

    Motivo e opcional e nunca obrigatorio (so vem de formulario
    antigo ja aberto)."""
    decidido = decidir(codigo, aprovar, user.get("id"), nome, motivo)
    efeito = _executar_efeito(decidido)
    avisado = _avisar_solicitante(decidido, rest)
    _gravar_historico_canal(decidido, rest)
    if decidido.get("mensagem_id") and decidido.get("canal_id"):
        try:
            rest("PATCH",
                 f"/channels/{decidido['canal_id']}/messages/"
                 f"{decidido['mensagem_id']}",
                 payload_mensagem(decidido))
        except Exception:
            pass
    return _resposta(
        f"{'✅ Aprovado' if decidido['status'] == 'aprovado' else '❌ Não aprovado'} "
        f"`{codigo}` por {nome}, em um clique. Efeito: {efeito}. "
        + ("Solicitante avisado no privado."
           if avisado else
           "Não consegui avisar o solicitante no privado."
           if avisado is False else
           "Decisão gravada no histórico."))


def decidir_painel(codigo, aprovar, nome):
    """Decisao do fundador no painel: um clique, mesmo efeito do Discord."""
    decidido = decidir(codigo, bool(aprovar), OWNER_ID, nome or "Paulo")
    efeito = _executar_efeito(decidido)
    try:
        rest = _rest_padrao
        _avisar_solicitante(decidido, rest)
        _gravar_historico_canal(decidido, rest)
        if decidido.get("mensagem_id") and decidido.get("canal_id"):
            rest("PATCH",
                 f"/channels/{decidido['canal_id']}/messages/"
                 f"{decidido['mensagem_id']}", payload_mensagem(decidido))
    except Exception:
        pass
    return {"ok": True, "codigo": decidido["codigo"],
            "status": decidido["status"], "efeito": efeito}


def _modal_decisao(codigo, aprovar):
    acao = "aprovar" if aprovar else "reprovar"
    return {"type": 9, "data": {
        "custom_id": f"{PREFIXO}modal_{acao}:{codigo}",
        "title": ("✅ Aprovar assunto" if aprovar
                  else "❌ Reprovar assunto")[:45],
        "components": [{"type": 1, "components": [{
            "type": 4, "custom_id": "motivo",
            "label": "Motivo da decisão (fica no histórico)",
            "style": 2, "required": False, "max_length": 500,
            "placeholder": "Ex.: conferido, documentos completos"}]}]}}


def tratar_interacao(interacao, rest=None):
    """Botoes/modal bbr_aprovacao_*. Retorna None para outros sistemas."""
    custom = str((interacao.get("data") or {}).get("custom_id", ""))
    if not custom.startswith(PREFIXO):
        return None
    rest = rest or _rest_padrao
    user = ((interacao.get("member") or {}).get("user")
            or interacao.get("user") or {})
    nome = user.get("global_name") or user.get("username") or user.get("id")
    try:
        if interacao.get("type") == 3:
            acao, _, codigo = custom[len(PREFIXO):].partition(":")
            assunto = buscar(codigo)
            if acao == "detalhes":
                dados = historico(codigo)
                linhas = [f"📋 **{assunto['titulo']}** (`{codigo}`)",
                          f"Status: **{assunto['status']}** · "
                          f"tipo {assunto['tipo']}",
                          f"O que é: {assunto['descricao']}",
                          f"Se aprovar: {assunto['impacto_aprovar']}",
                          f"Se reprovar: {assunto['impacto_reprovar']}",
                          "Histórico:"]
                for e in dados["historico"]:
                    linhas.append(
                        f"• {e['evento']} — {e['ator_nome'] or 'sistema'}"
                        + (f" — {e['detalhe']}" if e["detalhe"] else ""))
                return _resposta("\n".join(linhas))
            if acao in ("aprovar", "reprovar"):
                if assunto["status"] != "pendente":
                    return _resposta(
                        f"⚠️ Assunto já decidido: **{assunto['status']}** "
                        f"por {assunto['decidido_por_nome']}.")
                if not pode_decidir(assunto, interacao):
                    quem = assunto.get("cargos_nomes") or "o cargo indicado"
                    return _resposta(
                        f"🔒 Só quem tem o cargo de decisão ({quem}) ou o "
                        "Paulo pode aprovar ou não aprovar este assunto.")
                # Pedido do Paulo (2027-01-01): somente aprovo ou nao,
                # um clique, sem formulario/codigo/CONFIRMAR.
                return _decidir_e_responder(
                    codigo, acao == "aprovar", user, nome, "", rest)
            return _resposta("⚠️ Botão de aprovação não reconhecido.")
        if interacao.get("type") == 5:
            resto = custom[len(PREFIXO):]
            acao, _, codigo = resto.partition(":")
            if acao not in ("modal_aprovar", "modal_reprovar"):
                return _resposta("⚠️ Formulário de aprovação não reconhecido.")
            assunto = buscar(codigo)
            if not pode_decidir(assunto, interacao):
                return _resposta(
                    "🔒 Só quem tem o cargo de decisão ou o Paulo pode "
                    "aprovar/reprovar este assunto.")
            motivo = ""
            for linha in (interacao.get("data") or {}).get(
                    "components", []):
                for comp in linha.get("components", []):
                    if comp.get("custom_id") == "motivo":
                        motivo = str(comp.get("value") or "").strip()
            return _decidir_e_responder(
                codigo, acao == "modal_aprovar", user, nome, motivo,
                rest)
    except ErroAprovacao as exc:
        return _resposta(f"⚠️ {exc.mensagem}")
    return _resposta("⚠️ Interação de aprovação não reconhecida.")


def garantir_piloto(rest=None):
    """Cria/publica o assunto piloto uma unica vez. Retorna (assunto, novo).

    Idempotente entre restarts/deploys: se ja existe assunto do tipo
    piloto_teste (pendente ou decidido), nao posta outro. Se a
    publicacao anterior falhou antes de guardar a mensagem, tenta
    publicar o mesmo assunto de novo. Sem efeito real: aprovar ou
    reprovar so registra a decisao e o historico.
    """
    if os.environ.get("APROVACOES_PILOTO", "1") == "0":
        return None, False
    with _trava_piloto:
        return _garantir_piloto(rest)


def _garantir_piloto(rest=None):
    with _con() as con:
        row = con.execute(
            "SELECT * FROM aprovacoes_assuntos WHERE tipo='piloto_teste' "
            "ORDER BY criado_em LIMIT 1").fetchone()
    if row:
        assunto = _publico(row)
        if assunto["status"] == "pendente" and not assunto["mensagem_id"]:
            # Se o assunto ja foi postado por fora (ex.: token do host
            # invalido e postagem pelo conector), adota a mensagem
            # existente em vez de postar duplicado quando o token
            # voltar.
            try:
                recentes = (rest or _rest_padrao)(
                    "GET",
                    f"/channels/{assunto['canal_id']}/messages?limit=20")
                for msg in (recentes if isinstance(recentes, list) else []):
                    botoes = [b for linha in msg.get("components", [])
                              for b in linha.get("components", [])]
                    if any(assunto["codigo"] in str(
                            b.get("custom_id", "")) for b in botoes):
                        with _trava, _con() as con:
                            con.execute(
                                "UPDATE aprovacoes_assuntos SET "
                                "mensagem_id=? WHERE codigo=?",
                                (str(msg.get("id", "")),
                                 assunto["codigo"]))
                            con.commit()
                        return buscar(assunto["codigo"]), False
            except Exception:
                pass
            return publicar(assunto["codigo"], rest=rest), False
        if assunto["status"] == "pendente" and assunto["mensagem_id"]:
            # Atualiza botoes/texto da mensagem ja postada (um
            # clique, Aprovar/Nao aprovar) sem postar duplicado.
            try:
                (rest or _rest_padrao)(
                    "PATCH",
                    f"/channels/{assunto['canal_id']}/messages/"
                    f"{assunto['mensagem_id']}",
                    payload_mensagem(assunto))
            except Exception:
                pass
        return assunto, False
    assunto = criar_assunto(
        tipo="piloto_teste",
        titulo="PILOTO de teste — aprovações por cargo (sem efeito real)",
        canal_id=PILOTO_CANAL_ID,
        descricao="Assunto de teste do sistema novo de aprovação por "
                  "cargo, aprovado pelo Paulo para validar os botões "
                  "neste canal privado antes de expandir para "
                  "administração alta e líderes. Nada acontece no "
                  "jogo, em cargos ou em dinheiro.",
        contexto="Todo canal de líder/admin por cargo terá assuntos "
                 "explicados assim: o que é, quem pediu, contexto, "
                 "impacto de aprovar e de não aprovar, quem pode decidir "
                 "e prazo. Só quem tem o cargo decisor (neste piloto, "
                 "só o Paulo) consegue decidir, uma única vez, em um "
                 "clique e sem formulário.",
        impacto_aprovar="Registra APROVADO com seu nome, "
                        "trava os botões e grava no histórico. "
                        "Nenhum efeito real é executado.",
        impacto_reprovar="Registra NÃO APROVADO com seu nome, "
                         "trava os botões e grava no histórico. "
                         "Nenhum efeito real é executado.",
        solicitante_nome="Muse (piloto aprovado pelo Paulo)",
        guild_id=PILOTO_GUILD_ID,
        cargos_decisores=[],
        cargos_nomes="Somente o Paulo (fundador) — piloto",
        prazo_horas=168)
    return publicar(assunto["codigo"], rest=rest), True


_piloto_erro = ""


def estado_piloto():
    """Estado do piloto para o /health (sem codigo nem dados pessoais)."""
    try:
        with _con() as con:
            row = con.execute(
                "SELECT codigo,status,mensagem_id FROM "
                "aprovacoes_assuntos WHERE tipo='piloto_teste' "
                "ORDER BY criado_em LIMIT 1").fetchone()
        if not row:
            return {"existe": False, "publicado": False, "codigo": "",
                    "status": "", "erro": _piloto_erro}
        # O protocolo ja aparece publico no embed do assunto; expor
        # aqui permite conferir/postar o piloto se o token do host
        # estiver invalido.
        return {"existe": True, "publicado": bool(row["mensagem_id"]),
                "codigo": row["codigo"], "status": row["status"],
                "erro": _piloto_erro}
    except Exception as exc:
        return {"existe": False, "publicado": False, "status": "",
                "erro": type(exc).__name__}


def garantir_teste_manutencao_apk(rest=None):
    """Assunto de teste da manutencao dos APKs, uma unica vez.

    Pedido do Paulo (2027-01-01): decisao somente Aprovar/Nao
    aprovar, um clique. Este assunto valida o formato novo no tema
    manutencao/correcao de bug do APK, explicado com impacto, sem
    efeito real: nenhuma build e publicada nem promovida por ele.
    Idempotente entre deploys pelo tipo.
    """
    if os.environ.get("APROVACOES_PILOTO", "1") == "0":
        return None, False
    with _trava_piloto:
        with _con() as con:
            row = con.execute(
                "SELECT * FROM aprovacoes_assuntos WHERE "
                "tipo='manutencao_apk_teste' ORDER BY criado_em "
                "LIMIT 1").fetchone()
        if row:
            assunto = _publico(row)
            if assunto["status"] == "pendente" \
                    and not assunto["mensagem_id"]:
                return publicar(assunto["codigo"], rest=rest), False
            if assunto["status"] == "pendente" \
                    and assunto["mensagem_id"]:
                try:
                    (rest or _rest_padrao)(
                        "PATCH",
                        f"/channels/{assunto['canal_id']}/messages/"
                        f"{assunto['mensagem_id']}",
                        payload_mensagem(assunto))
                except Exception:
                    pass
            return assunto, False
        assunto = criar_assunto(
            tipo="manutencao_apk_teste",
            titulo="Manutenção dos APKs — correção de bug (teste, "
                   "sem publicar nada)",
            canal_id=PILOTO_CANAL_ID,
            descricao="Teste do formato novo de decisão na "
                      "manutenção dos APKs: quando uma correção de "
                      "bug do APK estiver pronta na fila segura, o "
                      "assunto chega explicado assim e o Paulo decide "
                      "em um clique, sem formulário, sem digitar "
                      "código COR-... e sem CONFIRMAR. Este assunto "
                      "é só teste: nenhuma correção, build ou "
                      "atualização é publicada por ele.",
            contexto="Regra da manutenção dos APKs: correção de "
                     "código nunca sobe sozinha. Aprovada, ela gera "
                     "build de teste, o Paulo entra e anda na "
                     "cidade, e só depois de confirmar o teste a "
                     "versão pode ser promovida para os jogadores. "
                     "Publicação continua decisão do fundador.",
            impacto_aprovar="Neste teste, só registra APROVADO com "
                            "seu nome e trava os botões. Numa "
                            "correção real, aprovar libera a "
                            "correção para gerar build de teste "
                            "(ainda sem publicar para jogadores).",
            impacto_reprovar="Neste teste, só registra NÃO "
                             "APROVADO com seu nome e trava os "
                             "botões. Numa correção real, não "
                             "aprovar cancela a correção: nada é "
                             "gerado, publicado ou promovido, e o "
                             "bug continua na fila para outra "
                             "solução.",
            solicitante_nome="Muse (teste pedido pelo Paulo)",
            guild_id=PILOTO_GUILD_ID,
            cargos_decisores=[],
            cargos_nomes="Somente o Paulo (fundador)",
            prazo_horas=168)
        return publicar(assunto["codigo"], rest=rest), True


def _efeito_correcao_cache_cidade(assunto):
    """Aprovar libera a COR-... para build de teste; nao aprovar
    cancela. Publicar para jogadores continua decisao do Paulo
    depois do teste de entrada."""
    import manutencao_ia
    codigo = str(assunto.get("efeito_ref") or "").strip().upper()
    if assunto.get("status") == "aprovado":
        cor = manutencao_ia.aprovar_correcao(codigo, "fundador")
        if not cor:
            return "correção não encontrada na fila da Guardiã"
        return (f"correção {cor['codigo']} aprovada e liberada "
                "para gerar build de teste (sem publicar para "
                "jogadores)")
    cor = manutencao_ia.recusar_correcao(codigo, "fundador")
    if not cor:
        return "correção não encontrada na fila da Guardiã"
    return (f"correção {cor['codigo']} cancelada; nada foi gerado "
            "nem publicado")


registrar_efeito("correcao_cache_cidade", _efeito_correcao_cache_cidade)


def _criar_assunto_cache(cor, codigo_forcado=""):
    return criar_assunto(
        tipo="correcao_cache_cidade",
        titulo="Correção real: erro ao baixar a cache da cidade",
        canal_id=PILOTO_CANAL_ID,
        descricao=(
            "Situação: no aparelho do Paulo o APK parou em "
            "'ERRO DE INSTALAÇÃO / Erro ao baixar: cache da "
            "cidade'. A manutenção dos APKs dizia que nenhuma "
            "correção esperava decisão porque o erro nunca "
            "tinha sido registrado na fila. Agora ele está "
            f"registrado como correção {cor['codigo']} "
            "aguardando a sua decisão, sem duplicar."),
        contexto=(
            "Ideia de melhoria: conferir o link e o arquivo "
            "da cache, tamanho e hash no update.json, "
            "retomada do download, espaço e permissão no "
            "aparelho e a extração dos arquivos da cidade, "
            "provando o download de ponta a ponta antes de "
            "entregar. Não desinstale nada por enquanto: "
            "desinstalar pode apagar a cache já baixada."),
        impacto_aprovar=(
            "Libera a correção para gerar build de teste. "
            "Nada é publicado para os jogadores: primeiro o "
            "download é provado, depois o Paulo testa "
            "entrando na cidade e só então decide publicar."),
        impacto_reprovar=(
            "Cancela esta correção: nada é gerado nem "
            "publicado, e o erro de download da cache "
            "continua sem correção na fila."),
        solicitante_nome="Muse (erro relatado pelo Paulo)",
        guild_id=PILOTO_GUILD_ID,
        cargos_decisores=[],
        cargos_nomes="Somente o Paulo (fundador)",
        prazo_horas=168,
        efeito_ref=cor["codigo"],
        codigo_forcado=codigo_forcado)


def garantir_correcao_cache_cidade(rest=None):
    """Correcao REAL do erro 'Erro ao baixar: cache da cidade'
    (print do Paulo, 2027-01-02), uma unica vez, explicada, com
    botoes Aprovar/Nao aprovar so para o Paulo. Idempotente pelo
    tipo entre deploys; nao duplica nem recria apos a decisao."""
    if os.environ.get("APROVACOES_PILOTO", "1") == "0":
        return None, False
    with _trava_piloto:
        with _con() as con:
            row = con.execute(
                "SELECT * FROM aprovacoes_assuntos WHERE "
                "tipo='correcao_cache_cidade' ORDER BY criado_em "
                "LIMIT 1").fetchone()
        if row:
            assunto = _publico(row)
            if assunto["status"] == "pendente" \
                    and not assunto["mensagem_id"]:
                return publicar(assunto["codigo"], rest=rest), False
            if assunto["status"] == "pendente" \
                    and assunto["mensagem_id"]:
                try:
                    (rest or _rest_padrao)(
                        "PATCH",
                        f"/channels/{assunto['canal_id']}/messages/"
                        f"{assunto['mensagem_id']}",
                        payload_mensagem(assunto))
                except Exception:
                    pass
            return assunto, False
        # Se o banco se perdeu num deploy mas a mensagem ja esta
        # no canal, adota a existente (mesmos codigos) em vez de
        # postar duplicado.
        try:
            recentes = (rest or _rest_padrao)(
                "GET", f"/channels/{PILOTO_CANAL_ID}/messages?limit=50")
        except Exception:
            recentes = []
        for msg in (recentes if isinstance(recentes, list) else []):
            titulos = [str(e.get("title") or "")
                       for e in msg.get("embeds", [])]
            if not any("Correção real: erro ao baixar a cache"
                       in t for t in titulos):
                continue
            botoes = [str(b.get("custom_id", ""))
                      for linha in msg.get("components", [])
                      for b in linha.get("components", [])]
            apr = next((b.split(":", 1)[1] for b in botoes
                        if b.startswith("bbr_aprovacao_aprovar:")),
                       "")
            texto = str(msg.get("embeds"))
            import re as _re
            m = _re.search(r"COR-[A-Z0-9]{6}", texto)
            if not apr:
                continue
            import manutencao_ia
            cor, _n = manutencao_ia.garantir_correcao_cache_cidade(
                codigo_forcado=m.group(0) if m else "")
            assunto = _criar_assunto_cache(cor, codigo_forcado=apr)
            with _trava, _con() as con:
                con.execute(
                    "UPDATE aprovacoes_assuntos SET mensagem_id=? "
                    "WHERE codigo=?",
                    (str(msg.get("id", "")), assunto["codigo"]))
                con.commit()
            return buscar(assunto["codigo"]), False
        import manutencao_ia
        cor, _nova = manutencao_ia.garantir_correcao_cache_cidade()
        assunto = _criar_assunto_cache(cor)
        return publicar(assunto["codigo"], rest=rest), True
