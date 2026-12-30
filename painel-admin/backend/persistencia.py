#!/usr/bin/env python3
"""Persistencia Bless Brasil: senhas salvas mesmo com disco efemero.

Problema: no Render free o disco apaga em deploy/restart e o servico
dorme sem uso. Contas de jogador, contas de administracao (fundador),
diamantes, processos etc. vivem em SQLite dentro de PAINEL_STATE_DIR.

Solucao sem gastar e sem conta nova (usa o que ja existe):
- BACKUP AUTOMATICO CRIPTOGRAFADO de todos os bancos do estado,
  enviado como anexo para o canal PRIVADO do Discord do Paulo
  (acessos-do-paulo, so ele e o bot; quem tem Administrator ve).
  Senha nunca vai em texto puro: dentro dos bancos so existe hash
  PBKDF2, e o arquivo inteiro ainda vai criptografado (chave derivada
  de segredo que ja vive nas variaveis do Render e sobrevive a deploy).
- RESTAURACAO AUTOMATICA no boot, ANTES de qualquer modulo abrir
  banco: se o estado local esta vazio (disco apagado), baixa o backup
  mais recente do canal privado, confere integridade e restaura.
  Resultado: Paulo cria login/senha uma vez e eles continuam valendo
  depois de deploy, restart e sono do Render. O servico pode dormir,
  mas acorda sozinho no primeiro acesso com tudo no lugar.
- INTERRUPTOR LIGA/DESLIGA (manutencao) somente do fundador: o sistema
  so "desliga" para jogadores/publico se o Paulo apertar o botao.
  Desligado = rotas publicas respondem manutencao; /health, login do
  painel e o proprio interruptor continuam acessiveis para ele religar.
  O estado do interruptor entra no backup (nao religa sozinho).
- CODIGO DE ATIVACAO NOVO: se mesmo assim nao houver admin restaurado
  (primeira vez ou backup impossivel), o fluxo existente de primeiro
  acesso gera codigo novo e posta so no canal privado, marcando o
  Paulo. Codigo antigo nunca e reaproveitado.

Variaveis (todas opcionais, padroes seguros):
- BLESS_BACKUP_CHAVE: segredo proprio do backup (recomendado definir
  no Render). Sem ele, a chave deriva de DISCORD_BOT_TOKEN +
  PAINEL_SENHA_HASH (ambos persistem nas variaveis do Render).
  ATENCAO: trocar esses segredos torna backups antigos ilegiveis;
  defina BLESS_BACKUP_CHAVE antes de trocar token/senha do painel.
- DISCORD_BACKUP_CHANNEL_ID: canal do backup (padrao: canal privado
  de acessos do Paulo).
- BLESS_BACKUP_INTERVALO_SEG: intervalo da checagem automatica
  (padrao 300s; so envia se algo mudou).
- BLESS_BACKUP_ATIVO=0 desliga o backup automatico (nao recomendado).

Nunca loga senha, codigo, token nem conteudo do backup.
"""
import hashlib
import hmac
import io
import json
import os
import secrets
import sqlite3
import threading
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
CANAL_PADRAO = "1587782029536264313"  # acessos-do-paulo (privado)
DONO_PADRAO = "1571870753819730053"   # Paulo (mencao no codigo novo)
MARCA = "BLESS-BACKUP-V1"
ARQUIVO_MANUTENCAO = "sistema-manutencao.json"
ARQUIVO_META = "persistencia-meta.json"
EXTENSOES = (".db", ".sqlite", ".sqlite3", ".json", ".jsonl")
# Arquivos grandes/transitorios que nao precisam voltar do backup.
IGNORAR = {"bless_brasil-espelho.db"}
LIMITE_ANEXO = 24 * 1024 * 1024  # margem abaixo do limite do Discord

_trava = threading.Lock()
_ultimo_hash = ""
_ultimo_backup_em = 0
_ultimo_erro = ""
_restaurado_em = 0


# ---------------- criptografia (stdlib, encrypt-then-MAC) ----------------

def _segredo():
    chave = os.environ.get("BLESS_BACKUP_CHAVE", "").strip()
    if chave:
        return chave.encode()
    partes = [os.environ.get("DISCORD_BOT_TOKEN", "").strip(),
              os.environ.get("PAINEL_SENHA_HASH", "").strip()]
    junto = "|".join(p for p in partes if p)
    return junto.encode() if junto else b""


def _derivar(segredo, salt):
    bruto = hashlib.pbkdf2_hmac("sha256", segredo, salt, 310000, dklen=64)
    return bruto[:32], bruto[32:]


def _fluxo(chave, nonce, tamanho):
    saida = bytearray()
    contador = 0
    while len(saida) < tamanho:
        saida += hmac.new(chave, nonce + contador.to_bytes(8, "big"),
                          hashlib.sha256).digest()
        contador += 1
    return bytes(saida[:tamanho])


def criptografar(dados, segredo=None):
    segredo = _segredo() if segredo is None else segredo
    if not segredo:
        raise ValueError("sem segredo para criptografar o backup")
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    k_enc, k_mac = _derivar(segredo, salt)
    fluxo = _fluxo(k_enc, nonce, len(dados))
    cifrado = bytes(a ^ b for a, b in zip(dados, fluxo))
    cabecalho = b"BBRBK1" + salt + nonce
    mac = hmac.new(k_mac, cabecalho + cifrado, hashlib.sha256).digest()
    return cabecalho + mac + cifrado


def descriptografar(pacote, segredo=None):
    segredo = _segredo() if segredo is None else segredo
    if not segredo or len(pacote) < 6 + 16 + 16 + 32:
        raise ValueError("backup invalido ou sem segredo")
    if pacote[:6] != b"BBRBK1":
        raise ValueError("formato de backup desconhecido")
    salt, nonce = pacote[6:22], pacote[22:38]
    mac, cifrado = pacote[38:70], pacote[70:]
    k_enc, k_mac = _derivar(segredo, salt)
    esperado = hmac.new(k_mac, pacote[:38] + cifrado,
                        hashlib.sha256).digest()
    if not hmac.compare_digest(mac, esperado):
        raise ValueError("backup adulterado ou chave diferente")
    fluxo = _fluxo(k_enc, nonce, len(cifrado))
    return bytes(a ^ b for a, b in zip(cifrado, fluxo))


# ---------------- interruptor liga/desliga (so fundador) ----------------

def manutencao_estado():
    try:
        dados = json.loads((STATE / ARQUIVO_MANUTENCAO).read_text(
            encoding="utf-8"))
        return {"desligado": bool(dados.get("desligado")),
                "motivo": str(dados.get("motivo", ""))[:200],
                "por": str(dados.get("por", ""))[:60],
                "em": int(dados.get("em") or 0)}
    except Exception:
        return {"desligado": False, "motivo": "", "por": "", "em": 0}


def manutencao_definir(desligado, por, motivo=""):
    """Chamar SOMENTE apos conferir papel fundador na rota."""
    STATE.mkdir(parents=True, exist_ok=True)
    estado = {"desligado": bool(desligado), "motivo": str(motivo)[:200],
              "por": str(por)[:60], "em": int(time.time())}
    tmp = STATE / (ARQUIVO_MANUTENCAO + ".tmp")
    tmp.write_text(json.dumps(estado, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(STATE / ARQUIVO_MANUTENCAO)
    return estado


def sistema_desligado():
    return manutencao_estado()["desligado"]


# ---------------- snapshot / restauracao local ----------------

def _arquivos_estado():
    if not STATE.exists():
        return []
    arquivos = []
    for caminho in sorted(STATE.rglob("*")):
        if not caminho.is_file() or caminho.name in IGNORAR:
            continue
        if caminho.suffix.lower() in EXTENSOES and \
                not caminho.name.endswith(".tmp"):
            arquivos.append(caminho)
    return arquivos


def _snapshot_zip():
    """Zip com copia consistente dos bancos (sqlite backup API)."""
    memoria = io.BytesIO()
    manifesto = {"versao": 1, "gerado_em": int(time.time()), "arquivos": []}
    with zipfile.ZipFile(memoria, "w", zipfile.ZIP_DEFLATED) as zf:
        for caminho in _arquivos_estado():
            relativo = caminho.relative_to(STATE).as_posix()
            if caminho.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
                destino = io.BytesIO()
                origem = sqlite3.connect(f"file:{caminho}?mode=ro",
                                         uri=True, timeout=10)
                try:
                    # backup() exige arquivo; usa temporario no estado
                    tmp = STATE / f".snap-{uuid.uuid4().hex}.db"
                    alvo = sqlite3.connect(tmp)
                    try:
                        origem.backup(alvo)
                    finally:
                        alvo.close()
                    dados = tmp.read_bytes()
                    tmp.unlink(missing_ok=True)
                finally:
                    origem.close()
            else:
                dados = caminho.read_bytes()
            zf.writestr(relativo, dados)
            manifesto["arquivos"].append(
                {"nome": relativo, "bytes": len(dados),
                 "sha256": hashlib.sha256(dados).hexdigest()})
        zf.writestr("manifesto.json",
                    json.dumps(manifesto, ensure_ascii=False))
    return memoria.getvalue(), manifesto


def _restaurar_zip(dados_zip):
    restaurados = []
    with zipfile.ZipFile(io.BytesIO(dados_zip)) as zf:
        for nome in zf.namelist():
            if nome == "manifesto.json":
                continue
            destino = (STATE / nome).resolve()
            if STATE.resolve() not in destino.parents and \
                    destino != STATE.resolve():
                raise ValueError("caminho fora do estado no backup")
            destino.parent.mkdir(parents=True, exist_ok=True)
            tmp = destino.with_suffix(destino.suffix + ".restaurando")
            tmp.write_bytes(zf.read(nome))
            tmp.replace(destino)
            restaurados.append(nome)
    return restaurados


def estado_local_vazio():
    """True se nao ha contas locais (disco apagado / primeira vez)."""
    for nome, tabela in (("admin-contas.db", "admin_usuarios"),
                         ("contas-jogador.db", "contas_jogador")):
        caminho = STATE / nome
        if caminho.exists() and caminho.stat().st_size > 0:
            try:
                con = sqlite3.connect(f"file:{caminho}?mode=ro",
                                      uri=True, timeout=3)
                try:
                    existe = con.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name=?", (tabela,)).fetchone()
                    if existe and con.execute(
                            f"SELECT COUNT(*) FROM {tabela}"
                    ).fetchone()[0]:
                        return False
                finally:
                    con.close()
            except Exception:
                continue
    return True


# ---------------- Discord (canal privado) ----------------

def _canal():
    return (os.environ.get("DISCORD_BACKUP_CHANNEL_ID", "").strip()
            or os.environ.get("DISCORD_ADMIN_SETUP_CHANNEL_ID", "").strip()
            or CANAL_PADRAO)


def _discord(metodo, caminho, dados=None, cabecalhos=None, timeout=30):
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        raise ValueError("DISCORD_BOT_TOKEN nao configurado")
    headers = {"Authorization": f"Bot {token}",
               "User-Agent": "BlessBrasilPainel/1.0"}
    headers.update(cabecalhos or {})
    req = urllib.request.Request(
        f"https://discord.com/api/v10{caminho}", data=dados,
        headers=headers, method=metodo)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        corpo = resp.read()
        return json.loads(corpo) if corpo else {}


def enviar_backup(motivo="automatico"):
    """Criptografa o estado e posta no canal privado. Retorna resumo."""
    global _ultimo_hash, _ultimo_backup_em, _ultimo_erro
    with _trava:
        dados_zip, manifesto = _snapshot_zip()
        pacote = criptografar(dados_zip)
        if len(pacote) > LIMITE_ANEXO:
            raise ValueError("backup maior que o limite do Discord; "
                             "reduza o estado ou use disco persistente")
        digest = hashlib.sha256(pacote).hexdigest()
        conteudo = hashlib.sha256(json.dumps(
            [(a["nome"], a["sha256"]) for a in manifesto["arquivos"]],
            sort_keys=True).encode()).hexdigest()
        if conteudo == _ultimo_hash and motivo == "automatico":
            return {"ok": True, "enviado": False, "motivo": "sem mudanca"}
        fronteira = "----BlessBackup" + uuid.uuid4().hex
        texto = (f"🔐 {MARCA} backup criptografado das contas e do "
                 f"sistema ({motivo}). Senhas so como hash, arquivo "
                 f"criptografado. sha256:{digest[:16]} "
                 f"arquivos:{len(manifesto['arquivos'])}")
        partes = []
        partes.append(
            f"--{fronteira}\r\nContent-Disposition: form-data; "
            f"name=\"payload_json\"\r\nContent-Type: application/json"
            f"\r\n\r\n".encode()
            + json.dumps({"content": texto,
                          "allowed_mentions": {"parse": []}}).encode()
            + b"\r\n")
        partes.append(
            f"--{fronteira}\r\nContent-Disposition: form-data; "
            f"name=\"files[0]\"; filename=\"bless-backup.bbrbk\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n".encode()
            + pacote + b"\r\n")
        partes.append(f"--{fronteira}--\r\n".encode())
        corpo = b"".join(partes)
        _discord("POST", f"/channels/{_canal()}/messages", corpo,
                 {"Content-Type":
                  f"multipart/form-data; boundary={fronteira}"})
        _ultimo_hash = conteudo
        _ultimo_backup_em = int(time.time())
        _ultimo_erro = ""
        return {"ok": True, "enviado": True, "bytes": len(pacote),
                "arquivos": len(manifesto["arquivos"]),
                "em": _ultimo_backup_em}


def _baixar_backup_mais_recente():
    mensagens = _discord(
        "GET", f"/channels/{_canal()}/messages?limit=50")
    for msg in mensagens:
        if MARCA not in str(msg.get("content", "")):
            continue
        for anexo in msg.get("attachments", []):
            if str(anexo.get("filename", "")).endswith(".bbrbk"):
                req = urllib.request.Request(
                    anexo["url"],
                    headers={"User-Agent": "BlessBrasilPainel/1.0"})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    return resp.read()
    return None


def restaurar_se_preciso():
    """Boot: se o disco apagou, restaura contas/admin do backup.

    Chamar no inicio do painel.py, antes de importar modulos que abrem
    banco. Nunca apaga estado local existente.
    """
    global _restaurado_em, _ultimo_erro
    if not estado_local_vazio():
        return {"ok": True, "restaurado": False, "motivo": "estado local"}
    try:
        pacote = _baixar_backup_mais_recente()
        if not pacote:
            return {"ok": True, "restaurado": False,
                    "motivo": "sem backup ainda (primeira vez)"}
        dados_zip = descriptografar(pacote)
        arquivos = _restaurar_zip(dados_zip)
        _restaurado_em = int(time.time())
        _ultimo_erro = ""
        print(f"Persistencia: {len(arquivos)} arquivo(s) restaurado(s) "
              f"do backup privado; contas e senhas preservadas.",
              flush=True)
        return {"ok": True, "restaurado": True, "arquivos": arquivos}
    except Exception as exc:
        _ultimo_erro = type(exc).__name__
        print(f"AVISO persistencia: nao restaurou ({_ultimo_erro}); "
              f"primeiro acesso com codigo novo no canal privado.",
              flush=True)
        return {"ok": False, "restaurado": False, "erro": _ultimo_erro}


def status():
    return {"backup_ativo": os.environ.get("BLESS_BACKUP_ATIVO", "1") != "0",
            "ultimo_backup_em": _ultimo_backup_em,
            "restaurado_em": _restaurado_em,
            "ultimo_erro": _ultimo_erro,
            "manutencao": manutencao_estado(),
            "segredo_configurado": bool(_segredo()),
            "chave_propria": bool(
                os.environ.get("BLESS_BACKUP_CHAVE", "").strip())}


def iniciar_agendador():
    """Thread: backup automatico quando algo muda (conta nova etc.)."""
    if os.environ.get("BLESS_BACKUP_ATIVO", "1") == "0":
        return
    intervalo = max(60, int(os.environ.get(
        "BLESS_BACKUP_INTERVALO_SEG", "300")))

    def laco():
        time.sleep(20)
        while True:
            try:
                enviar_backup("automatico")
            except Exception as exc:
                globals()["_ultimo_erro"] = type(exc).__name__
            time.sleep(intervalo)

    threading.Thread(target=laco, daemon=True,
                     name="persistencia-backup").start()
