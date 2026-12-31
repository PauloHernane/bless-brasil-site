#!/usr/bin/env python3
"""Testes: admin puxa documentos/ficha do líder, lista vinculados,
fundador é exceção e toda consulta fica auditada com protocolo."""
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="bbr-doc-admin-"))
os.environ["PAINEL_STATE_DIR"] = str(TMP)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
import documentos_admin as da  # noqa: E402

AGORA = int(time.time())


def _db(nome, script, linhas=()):
    con = sqlite3.connect(TMP / nome)
    con.executescript(script)
    for sql, args in linhas:
        con.execute(sql, args)
    con.commit()
    con.close()


_db("cartorio-justica.db", """
CREATE TABLE cidadaos(nick TEXT PRIMARY KEY, discord_user_id TEXT,
  cpf TEXT, rg TEXT, status TEXT, cargo_justica TEXT,
  criado_em INTEGER, atualizado_em INTEGER);
CREATE TABLE documentos(id INTEGER PRIMARY KEY, nick TEXT, tipo TEXT,
  numero TEXT, detalhe TEXT, protocolo TEXT, emitido_em INTEGER,
  validade_em INTEGER, assinatura TEXT, status TEXT);
CREATE TABLE processos(protocolo TEXT, nick TEXT, crime TEXT, status TEXT,
  pena_min INTEGER, multa INTEGER, decisao TEXT, criado_em INTEGER);
CREATE TABLE historico(id INTEGER PRIMARY KEY, nick TEXT, tipo TEXT,
  texto TEXT, protocolo TEXT, criado_em INTEGER);
""", [
    ("INSERT INTO cidadaos VALUES(?,?,?,?,?,?,?,?)",
     ("Murillo_Russo", "111", "000.000.000-00", "00.000.000-0",
      "CIDADAO", "", AGORA, AGORA)),
    ("INSERT INTO cidadaos VALUES(?,?,?,?,?,?,?,?)",
     ("Dg_Games", "999", "111.111.111-11", "11.111.111-1",
      "CIDADAO", "prefeito", AGORA, AGORA)),
    ("INSERT INTO documentos VALUES(1,?,?,?,?,?,?,?,?,?)",
     ("Murillo_Russo", "CPF", "123.456.789-09", "Cadastro cidadão",
      "DOC-AAA", AGORA, AGORA + 86400 * 365, "ASS1", "VALIDO")),
    ("INSERT INTO documentos VALUES(2,?,?,?,?,?,?,?,?,?)",
     ("Murillo_Russo", "CNH", "CNH-BBR-123", "CNH da cidade",
      "DOC-BBB", AGORA, AGORA + 86400 * 365, "ASS2", "VALIDO")),
    ("INSERT INTO documentos VALUES(3,?,?,?,?,?,?,?,?,?)",
     ("Dg_Games", "CPF", "987.654.321-00", "Cadastro cidadão",
      "DOC-CCC", AGORA, AGORA + 86400 * 365, "ASS3", "VALIDO")),
])

_db("contas-jogador.db", """
CREATE TABLE contas_jogador(id TEXT PRIMARY KEY, nick TEXT, email TEXT,
  servidor_principal TEXT, status TEXT, papel TEXT, organizacao TEXT,
  criado_em INTEGER, ultimo_login_em INTEGER);
CREATE TABLE conta_servidores(conta_id TEXT, servidor TEXT, nick TEXT,
  criado_em INTEGER, ultimo_login_em INTEGER);
""", [
    ("INSERT INTO contas_jogador VALUES(?,?,?,?,?,?,?,?,?)",
     ("c1", "Murillo_Russo", "murillo@exemplo.com", "brasilia", "ATIVA",
      "jogador", "Exército Brasileiro", AGORA, AGORA)),
    ("INSERT INTO contas_jogador VALUES(?,?,?,?,?,?,?,?,?)",
     ("c2", "Dg_Games", "paulo@exemplo.com", "brasilia", "ATIVA",
      "fundador", "Prefeitura", AGORA, AGORA)),
    ("INSERT INTO conta_servidores VALUES(?,?,?,?,?)",
     ("c1", "brasilia", "Murillo_Russo", AGORA, AGORA)),
])

_db("cadastro-discord.db", """
CREATE TABLE conta_discord_vinculo(discord_user_id TEXT PRIMARY KEY,
  conta_id TEXT, discord_nick TEXT, nick TEXT, servidor TEXT,
  vinculado_em INTEGER, atualizado_em INTEGER);
""", [
    ("INSERT INTO conta_discord_vinculo VALUES(?,?,?,?,?,?,?)",
     ("111", "c1", "murillo_russo", "Murillo_Russo", "brasilia",
      AGORA, AGORA)),
])

_db("recrutamento.db", """
CREATE TABLE recrutamento_candidaturas(codigo TEXT, organizacao TEXT,
  nick TEXT, status TEXT, criado_em INTEGER, decidido_em INTEGER,
  motivo TEXT);
CREATE TABLE recrutamento_setagem_cargo(codigo TEXT, organizacao TEXT,
  cargo_nome TEXT, status TEXT, executado_em INTEGER,
  solicitado_em INTEGER);
""", [
    ("INSERT INTO recrutamento_candidaturas VALUES(?,?,?,?,?,?,?)",
     ("BBR-REC-000010", "Exército Brasileiro", "Murillo_Russo",
      "aprovada", AGORA, AGORA, "")),
    ("INSERT INTO recrutamento_setagem_cargo VALUES(?,?,?,?,?,?)",
     ("BBR-REC-000010", "Exército Brasileiro", "Líder do EB",
      "executado", AGORA, AGORA)),
])

_db("discord-painel.db", """
CREATE TABLE cadastros_players(id TEXT, nick TEXT, organizacao_id TEXT,
  organizacao_nome TEXT, status TEXT, criado_em INTEGER);
""")

falhas = []


def check(nome, cond):
    print(("OK  " if cond else "FALHA ") + nome)
    if not cond:
        falhas.append(nome)


# 1. Admin puxa ficha completa do líder
ficha = da.puxar("murillo_russo", "Admin_Melzinha", "administrador")
check("encontrou líder", ficha["encontrado"] and ficha["nick"] == "Murillo_Russo")
check("é líder do EB", ficha["lideranca"]["eh_lider"]
      and ficha["lideranca"]["organizacao"] == "Exército Brasileiro")
check("documentos puxados", ficha["total_documentos"] == 2
      and ficha["documentos"][0]["numero"])
check("vinculado conta+discord+servidor",
      ficha["vinculados"]["conta_site"]["vinculada"]
      and ficha["vinculados"]["discord"]["vinculado"]
      and ficha["vinculados"]["servidores"][0]["servidor"] == "brasilia")
check("email mascarado", "@" in ficha["vinculados"]["conta_site"]
      ["email_mascarado"] and "murillo@" not in
      ficha["vinculados"]["conta_site"]["email_mascarado"])
check("protocolo da consulta", ficha["protocolo_consulta"].startswith("BBR-DOC-"))
texto = da.texto_ficha(ficha)
check("texto discord mascarado", "123.456.789-09" not in texto
      and "FICHA COMPLETA" in texto)

# 2. Fundador é exceção: admin não puxa, fundador puxa
try:
    da.puxar("Dg_Games", "Admin_Melzinha", "administrador")
    check("admin barrado no fundador", False)
except da.ErroDocumentos as exc:
    check("admin barrado no fundador", exc.status == 403)
ficha_fundador = da.puxar("Dg_Games", "Paulo", "fundador")
check("fundador puxa a própria ficha", ficha_fundador["encontrado"])

# 3. Quem não é admin não puxa ninguém
try:
    da.puxar("Murillo_Russo", "Jogador_X", "jogador")
    check("jogador barrado", False)
except da.ErroDocumentos as exc:
    check("jogador barrado", exc.status == 403)

# 4. Lista de vinculados: fundador protegido p/ admin, aberto p/ fundador
lista = da.lista_vinculados("Admin_Melzinha", "administrador")
por_nick = {i["nick"]: i for i in lista["vinculados"]}
check("lista tem líder vinculado", por_nick["Murillo_Russo"]["eh_lider"]
      and por_nick["Murillo_Russo"]["discord_vinculado"]
      and por_nick["Murillo_Russo"]["conta_site"])
check("fundador protegido na lista", por_nick["Dg_Games"]["protegido"]
      and "total_documentos" not in por_nick["Dg_Games"])
lista_f = da.lista_vinculados("Paulo", "fundador")
por_nick_f = {i["nick"]: i for i in lista_f["vinculados"]}
check("fundador vê a lista completa",
      not por_nick_f["Dg_Games"]["protegido"])

# 5. Não encontrado sugere parecidos; auditoria registrou tudo
falta = da.puxar("Murillo", "Admin_Melzinha", "administrador")
check("sugestão de parecido", not falta["encontrado"]
      and "Murillo_Russo" in falta["sugestoes"])
aud = da.auditoria(20)
resultados = {a["resultado"] for a in aud}
check("auditoria com ok/barrado/nao_encontrado",
      {"ok", "barrado_fundador_excecao", "nao_encontrado"} <= resultados)

print(f"\n{6 + 2 + 1 + 3 + 2 - len(falhas)}/14 testes passaram"
      if not falhas else f"\nFALHAS: {falhas}")
sys.exit(1 if falhas else 0)
