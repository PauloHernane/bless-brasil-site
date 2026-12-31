#!/usr/bin/env python3
"""Bless Brasil — subir, salvar, ler, baixar, autorizar e distribuir gamemode.

Somente biblioteca padrão do Python (roda local e no Render sem instalar nada).

Fluxo:
  upload -> quarentena + validação automática -> aguardando_aprovacao
         -> aprovada (só fundador/Pipa, com token) -> distribuida (pacote+manifesto)
         -> rollback volta para a versão distribuída anterior da mesma cidade.
  reprovada fica guardada para leitura, nunca distribui.

Toda ação gera protocolo BBR-GM-000001 e entra na auditoria.
Segredo (token/RCON/chave privada) detectado no arquivo bloqueia a aprovação.
Nada aqui faz deploy no servidor de jogo: distribuir gera o pacote oficial
assinado por hash para a etapa seguinte (OptikLink), que exige aprovação à parte.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import sqlite3
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
_ESTADO = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
DATA = Path(os.environ.get("BLESS_GM_DATA", _ESTADO / "gamemodes"))
VAULT = DATA / "cofre"          # arquivos originais, por hash
PACKAGES = DATA / "distribuicao"  # pacotes oficiais gerados
DB_PATH = DATA / "gamemodes.db"
MAX_BYTES = int(os.environ.get("BLESS_GM_MAX_MB", "200")) * 1024 * 1024
CIDADES = ("brasilia", "rio", "goias", "teste")
EXTENSOES = {".pwn", ".amx", ".zip", ".inc"}
def token_configurado() -> bool:
    return bool(os.environ.get("BLESS_GAMEMODE_ADMIN_TOKEN", "").strip())


def token_valido(enviado: str) -> bool:
    """Token do fundador/Pipa, criado pelo /chave e colado no Render.

    Sem token configurado, ninguem autoriza/distribui/baixa por token
    (o fundador ainda pode pela sessao do painel).
    """
    esperado = os.environ.get("BLESS_GAMEMODE_ADMIN_TOKEN", "").strip()
    return bool(esperado) and hmac.compare_digest(
        (enviado or "").strip(), esperado)

_LOCK = threading.Lock()

# Padrões de segredo que nunca podem ir numa gamemode distribuída.
SEGREDOS = [
    ("token_discord", re.compile(r"[A-Za-z0-9_-]{24,}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}")),
    ("chave_privada", re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("rcon_server_cfg", re.compile(r"(?im)^\s*rcon_password\s+(?!changeme\b)\S+")),
    ("senha_em_codigo", re.compile(r"(?i)(password|senha|api[_-]?key|secret)\s*[:=]\s*[\"'][^\"']{8,}[\"']")),
]


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    VAULT.mkdir(parents=True, exist_ok=True)
    PACKAGES.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS gamemodes(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          protocolo TEXT UNIQUE, cidade TEXT, versao INTEGER,
          nome TEXT, autor TEXT, changelog TEXT, arquivo TEXT,
          sha256 TEXT, tamanho INTEGER, estado TEXT,
          validacao TEXT, criado_em TEXT, decidido_por TEXT, decidido_em TEXT,
          pacote TEXT, UNIQUE(cidade, sha256));
        CREATE TABLE IF NOT EXISTS auditoria(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          protocolo TEXT, acao TEXT, quem TEXT, detalhe TEXT, em TEXT);
        """
    )
    return conn


def auditar(conn, protocolo, acao, quem, detalhe=""):
    conn.execute(
        "INSERT INTO auditoria(protocolo,acao,quem,detalhe,em) VALUES(?,?,?,?,?)",
        (protocolo, acao, quem, detalhe, agora()),
    )


def validar(nome: str, dados: bytes) -> dict:
    """Validação automática antes de qualquer aprovação humana."""
    problemas, avisos, arquivos = [], [], []
    ext = Path(nome).suffix.lower()
    if ext not in EXTENSOES:
        problemas.append(f"extensão não aceita: {ext or '(sem extensão)'}")
    if not dados:
        problemas.append("arquivo vazio")
    if len(dados) > MAX_BYTES:
        problemas.append(f"maior que {MAX_BYTES // 1024 // 1024} MB")
    textos = []
    if ext == ".zip" and dados:
        try:
            with zipfile.ZipFile(io.BytesIO(dados)) as z:
                for info in z.infolist():
                    arquivos.append(info.filename)
                    if info.filename.startswith("/") or ".." in Path(info.filename).parts:
                        problemas.append(f"caminho perigoso no zip: {info.filename}")
                    if Path(info.filename).suffix.lower() in {".pwn", ".inc", ".cfg", ".ini", ".txt", ".json"} \
                            and info.file_size <= 5 * 1024 * 1024:
                        textos.append(z.read(info).decode("utf-8", "ignore"))
                if not any(a.lower().endswith((".pwn", ".amx")) for a in arquivos):
                    avisos.append("zip sem .pwn/.amx visível")
        except zipfile.BadZipFile:
            problemas.append("zip corrompido")
    elif ext in {".pwn", ".inc"}:
        textos.append(dados.decode("utf-8", "ignore"))
        arquivos = [nome]
    else:
        arquivos = [nome]
    achados = sorted({rotulo for texto in textos for rotulo, rx in SEGREDOS if rx.search(texto)})
    if achados:
        problemas.append("segredo detectado: " + ", ".join(achados))
    return {"ok": not problemas, "problemas": problemas, "avisos": avisos,
            "arquivos": arquivos[:200], "total_arquivos": len(arquivos)}


def salvar_upload(cidade, nome, autor, changelog, dados) -> dict:
    cidade = (cidade or "teste").lower()
    if cidade not in CIDADES:
        raise ValueError(f"cidade inválida: {cidade}")
    nome = Path(nome or "gamemode.pwn").name
    sha = hashlib.sha256(dados).hexdigest()
    validacao = validar(nome, dados)
    with _LOCK, db() as conn:
        existente = conn.execute(
            "SELECT * FROM gamemodes WHERE cidade=? AND sha256=?", (cidade, sha)).fetchone()
        if existente:
            return {**dict(existente), "duplicada": True}
        destino = VAULT / f"{sha}{Path(nome).suffix.lower()}"
        destino.write_bytes(dados)
        versao = (conn.execute(
            "SELECT COALESCE(MAX(versao),0)+1 v FROM gamemodes WHERE cidade=?",
            (cidade,)).fetchone()["v"])
        estado = "aguardando_aprovacao" if validacao["ok"] else "reprovada_validacao"
        cur = conn.execute(
            """INSERT INTO gamemodes(cidade,versao,nome,autor,changelog,arquivo,sha256,
               tamanho,estado,validacao,criado_em) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (cidade, versao, nome, autor or "desconhecido", changelog or "",
             str(destino), sha, len(dados), estado, json.dumps(validacao), agora()))
        protocolo = f"BBR-GM-{cur.lastrowid:06d}"
        conn.execute("UPDATE gamemodes SET protocolo=? WHERE id=?", (protocolo, cur.lastrowid))
        auditar(conn, protocolo, "upload", autor or "desconhecido",
                f"{cidade} v{versao} {nome} estado={estado}")
        linha = conn.execute("SELECT * FROM gamemodes WHERE id=?", (cur.lastrowid,)).fetchone()
    return {**dict(linha), "duplicada": False}


def ler(protocolo: str) -> dict | None:
    """Pipa lê: detalhe completo + auditoria daquela gamemode."""
    with db() as conn:
        linha = conn.execute("SELECT * FROM gamemodes WHERE protocolo=?", (protocolo,)).fetchone()
        if not linha:
            return None
        item = dict(linha)
        item["validacao"] = json.loads(item["validacao"] or "{}")
        item.pop("arquivo", None)  # caminho interno não sai na API
        item["auditoria"] = [dict(r) for r in conn.execute(
            "SELECT acao,quem,detalhe,em FROM auditoria WHERE protocolo=? ORDER BY id",
            (protocolo,))]
    return item


def listar(cidade: str = "") -> list[dict]:
    with db() as conn:
        q = "SELECT protocolo,cidade,versao,nome,autor,tamanho,estado,sha256,criado_em FROM gamemodes"
        args = ()
        if cidade:
            q += " WHERE cidade=?"
            args = (cidade,)
        return [dict(r) for r in conn.execute(q + " ORDER BY id DESC", args)]


def _linha(conn, protocolo):
    linha = conn.execute("SELECT * FROM gamemodes WHERE protocolo=?", (protocolo,)).fetchone()
    if not linha:
        raise KeyError("protocolo não encontrado")
    return linha


def autorizar(protocolo: str, quem: str, aprovar: bool, motivo: str = "") -> dict:
    """Autorização: só quem tem o token do fundador/Pipa (checado no HTTP)."""
    with _LOCK, db() as conn:
        linha = _linha(conn, protocolo)
        if linha["estado"] != "aguardando_aprovacao":
            raise ValueError(f"não está aguardando aprovação (estado: {linha['estado']})")
        estado = "aprovada" if aprovar else "reprovada"
        conn.execute(
            "UPDATE gamemodes SET estado=?,decidido_por=?,decidido_em=? WHERE protocolo=?",
            (estado, quem, agora(), protocolo))
        auditar(conn, protocolo, "aprovou" if aprovar else "reprovou", quem, motivo)
    return ler(protocolo)


def distribuir(protocolo: str, quem: str) -> dict:
    """Gera pacote oficial (arquivo + manifesto com hash) da versão aprovada."""
    with _LOCK, db() as conn:
        linha = _linha(conn, protocolo)
        if linha["estado"] != "aprovada":
            raise ValueError(f"só distribui aprovada (estado: {linha['estado']})")
        manifesto = {
            "protocolo": protocolo, "cidade": linha["cidade"], "versao": linha["versao"],
            "nome": linha["nome"], "autor": linha["autor"], "changelog": linha["changelog"],
            "sha256": linha["sha256"], "tamanho": linha["tamanho"],
            "aprovada_por": linha["decidido_por"], "distribuida_por": quem,
            "distribuida_em": agora(),
        }
        pacote = PACKAGES / f"{linha['cidade']}-v{linha['versao']}-{protocolo}.zip"
        with zipfile.ZipFile(pacote, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(linha["arquivo"], arcname=linha["nome"])
            z.writestr("MANIFESTO.json", json.dumps(manifesto, ensure_ascii=False, indent=2))
        conn.execute(
            "UPDATE gamemodes SET estado='substituida' WHERE cidade=? AND estado='distribuida'",
            (linha["cidade"],))
        conn.execute(
            "UPDATE gamemodes SET estado='distribuida',pacote=? WHERE protocolo=?",
            (str(pacote), protocolo))
        auditar(conn, protocolo, "distribuiu", quem, pacote.name)
    return ler(protocolo)


def rollback(cidade: str, quem: str) -> dict:
    """Volta a cidade para a versão distribuída anterior (substituida mais recente)."""
    with _LOCK, db() as conn:
        atual = conn.execute(
            "SELECT * FROM gamemodes WHERE cidade=? AND estado='distribuida'",
            (cidade,)).fetchone()
        anterior = conn.execute(
            """SELECT * FROM gamemodes WHERE cidade=? AND estado='substituida'
               ORDER BY versao DESC LIMIT 1""", (cidade,)).fetchone()
        if not anterior:
            raise ValueError("não há versão anterior para rollback")
        if atual:
            conn.execute("UPDATE gamemodes SET estado='rollback' WHERE id=?", (atual["id"],))
            auditar(conn, atual["protocolo"], "rollback_saiu", quem, f"voltou para {anterior['protocolo']}")
        conn.execute("UPDATE gamemodes SET estado='distribuida' WHERE id=?", (anterior["id"],))
        auditar(conn, anterior["protocolo"], "rollback_voltou", quem, cidade)
        protocolo = anterior["protocolo"]
    return ler(protocolo)


def baixar(protocolo: str, quem: str = "pipa") -> tuple[str, bytes]:
    """Pipa baixa: pacote distribuído se existir, senão o arquivo original."""
    with db() as conn:
        linha = _linha(conn, protocolo)
        caminho = Path(linha["pacote"]) if linha["pacote"] else Path(linha["arquivo"])
        nome = caminho.name if linha["pacote"] else linha["nome"]
        if not caminho.exists():
            raise ValueError(
                "arquivo nao esta mais no disco do servidor (disco "
                "efemero do Render); suba a gamemode de novo")
        dados = caminho.read_bytes()
        auditar(conn, protocolo, "baixou", quem, nome)
        conn.commit()
    return nome, dados


