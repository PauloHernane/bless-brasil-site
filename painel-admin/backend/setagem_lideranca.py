"""Trava de setagem de liderança — Bless Brasil (regra de Paulo, 2027-01-01).

Pessoa setada no painel ou no Discord por Paulo só recebe posse/liderança
de organização/corporação/gangue/facção depois de confirmar, com o MESMO
nome (nick):
  1. logou na cidade (conta existe e já entrou/spawnou);
  2. cadastro completo (conta registrada com os campos obrigatórios);
  3. registrado na cidade (arquivo da conta em scriptfiles/Contas/<nick>.ini).
Mais: regra dos 10 quando aplicável (líder novo/comprado: líder+10=11) e
aprovação do fundador (só Paulo, um clique). Sem qualquer item, NADA é
setado — nem Discord, nem site, nem jogo. Tudo fica em auditoria.

Este módulo é a trava + fila para o jogo. O painel escreve a ordem em
scriptfiles/SetagemLideranca/fila.ini (via OptikLink, padrão já usado);
o filterscript setagem_lideranca.pwn lê, confere de novo na cidade,
seta OrgLider na conta e devolve confirmacao.ini.
"""
import json
import re
import sqlite3
import threading
from datetime import datetime, timezone

_trava = threading.Lock()
import os as _os
DB_PADRAO = _os.path.join(_os.environ.get("PAINEL_STATE_DIR", "."), "setagem_lideranca.db")
NICK_RE = re.compile(r"^[A-Za-z0-9_\.\[\]\(\)]{3,24}$")
# Campos que provam cadastro completo na conta da cidade (Contas/<nick>.ini).
# Senha nunca é lida nem guardada: só a existência da chave conta.
CAMPOS_CADASTRO = ("Senha", "Level", "Dinheiro")


class ErroSetagem(Exception):
    def __init__(self, mensagem, status=409):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.status = status


def _agora():
    return datetime.now(timezone.utc).isoformat()


def _con(db=DB_PADRAO):
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS setagem_lideranca(
        id INTEGER PRIMARY KEY AUTOINCREMENT, codigo TEXT, nick TEXT,
        organizacao TEXT, org_id INTEGER, discord_user_id TEXT,
        origem TEXT, status TEXT, verificacao_json TEXT,
        equipe_confirmada INTEGER DEFAULT 0, aprovado_por TEXT,
        criado_em TEXT, atualizado_em TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS setagem_auditoria(
        id INTEGER PRIMARY KEY AUTOINCREMENT, setagem_id INTEGER,
        evento TEXT, ator TEXT, detalhe TEXT, criado_em TEXT)""")
    return con


def _auditar(con, sid, evento, ator, detalhe=""):
    con.execute("INSERT INTO setagem_auditoria(setagem_id,evento,ator,"
                "detalhe,criado_em) VALUES(?,?,?,?,?)",
                (sid, evento, ator, detalhe, _agora()))


def parse_conta_ini(texto):
    """Lê Contas/<nick>.ini sem guardar senha (só marca presença)."""
    campos = {}
    for linha in str(texto or "").splitlines():
        if "=" in linha:
            chave, valor = linha.split("=", 1)
            chave = chave.strip()
            campos[chave] = "***" if "senha" in chave.lower() else valor.strip()
    return campos


def verificar_cidade(nick, conta_ini_texto, logou_na_cidade):
    """Os 3 itens de Paulo. Retorna (ok, pendencias, detalhe)."""
    pendencias = []
    if not NICK_RE.match(str(nick or "")):
        pendencias.append("nick invalido")
    campos = parse_conta_ini(conta_ini_texto)
    registrado = bool(campos)
    if not registrado:
        pendencias.append("nao registrado na cidade (sem Contas/<nick>.ini)")
    faltando = [c for c in CAMPOS_CADASTRO if c not in campos]
    if registrado and faltando:
        pendencias.append("cadastro incompleto: falta " + ", ".join(faltando))
    if not logou_na_cidade:
        pendencias.append("ainda nao logou na cidade com esse nome")
    detalhe = {"registrado_cidade": registrado,
               "cadastro_completo": registrado and not faltando,
               "logou_cidade": bool(logou_na_cidade),
               "org_atual": campos.get("OrgLider", "0")}
    return (not pendencias), pendencias, detalhe


def solicitar(nick, organizacao, org_id, discord_user_id, origem,
              conta_ini_texto, logou_na_cidade, equipe_nicks=None,
              org_paga_ou_nova=True, db=DB_PADRAO):
    """Cria pedido já com a trava. Não seta nada."""
    if origem not in ("painel", "discord"):
        raise ErroSetagem("origem deve ser painel ou discord", 400)
    ok, pendencias, detalhe = verificar_cidade(
        nick, conta_ini_texto, logou_na_cidade)
    equipe = [n for n in (equipe_nicks or []) if n and n != nick]
    if org_paga_ou_nova and len(set(equipe)) < 10:
        pendencias.append(
            f"regra dos 10: {len(set(equipe))}/10 pessoas confirmadas")
    status = "aguardando_fundador" if not pendencias else "travado_verificacao"
    with _trava, _con(db) as con:
        cur = con.execute(
            "INSERT INTO setagem_lideranca(codigo,nick,organizacao,org_id,"
            "discord_user_id,origem,status,verificacao_json,"
            "equipe_confirmada,criado_em,atualizado_em) "
            "VALUES('',?,?,?,?,?,?,?,?,?,?)",
            (nick, organizacao, int(org_id), str(discord_user_id or ""),
             origem, status,
             json.dumps({"pendencias": pendencias, **detalhe},
                        ensure_ascii=False),
             len(set(equipe)), _agora(), _agora()))
        sid = cur.lastrowid
        codigo = f"SET-LID-{sid:06d}"
        con.execute("UPDATE setagem_lideranca SET codigo=? WHERE id=?",
                    (codigo, sid))
        _auditar(con, sid, "solicitado", origem,
                 f"{nick} -> {organizacao}; status={status}; "
                 f"pendencias={'; '.join(pendencias) or 'nenhuma'}")
        con.commit()
    return {"id": sid, "codigo": codigo, "status": status,
            "pendencias": pendencias, "verificacao": detalhe}


def aprovar_fundador(sid, aprovado_por_id, owner_id, db=DB_PADRAO):
    """Só Paulo aprova; pedido travado nunca aprova."""
    if str(aprovado_por_id) != str(owner_id):
        raise ErroSetagem("so o fundador aprova a setagem", 403)
    with _trava, _con(db) as con:
        row = con.execute("SELECT * FROM setagem_lideranca WHERE id=?",
                          (sid,)).fetchone()
        if not row:
            raise ErroSetagem("setagem nao encontrada", 404)
        if row["status"] != "aguardando_fundador":
            raise ErroSetagem(
                f"trava: setagem esta {row['status']}; nada setado")
        con.execute("UPDATE setagem_lideranca SET status='aprovado',"
                    "aprovado_por=?,atualizado_em=? WHERE id=?",
                    (str(aprovado_por_id), _agora(), sid))
        _auditar(con, sid, "aprovado_fundador", str(aprovado_por_id),
                 f"{row['nick']} -> {row['organizacao']}")
        con.commit()
        return dict(row)


def ordem_para_jogo(sid, db=DB_PADRAO):
    """INI da fila da cidade. Só depois da aprovação do fundador.
    Ordem de Paulo: Discord -> site -> jogo, mesmo nome nos três."""
    with _trava, _con(db) as con:
        row = con.execute("SELECT * FROM setagem_lideranca WHERE id=?",
                          (sid,)).fetchone()
        if not row or row["status"] != "aprovado":
            raise ErroSetagem("ordem ao jogo so apos aprovacao do fundador")
        _auditar(con, sid, "ordem_jogo_gerada", "sistema", row["codigo"])
        con.commit()
    return ("[setagem]\n"
            f"codigo={row['codigo']}\n"
            f"nick={row['nick']}\n"
            f"organizacao={row['organizacao']}\n"
            f"org_id={row['org_id']}\n"
            f"discord_user_id={row['discord_user_id']}\n"
            f"origem={row['origem']}\n"
            "acao=setar_lider\n")


def registrar_confirmacao_jogo(sid, sucesso, detalhe, db=DB_PADRAO):
    with _trava, _con(db) as con:
        status = "setado_jogo" if sucesso else "falhou_jogo"
        con.execute("UPDATE setagem_lideranca SET status=?,"
                    "atualizado_em=? WHERE id=?", (status, _agora(), sid))
        _auditar(con, sid, status, "jogo", detalhe)
        con.commit()
    return status


def auditoria(sid, db=DB_PADRAO):
    with _con(db) as con:
        return [dict(r) for r in con.execute(
            "SELECT evento,ator,detalhe,criado_em FROM setagem_auditoria "
            "WHERE setagem_id=? ORDER BY id", (sid,))]
