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
_backup_agendado = False
_busca_admins_ativa = False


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


def _restaurar_zip(dados_zip, somente=None):
    restaurados = []
    with zipfile.ZipFile(io.BytesIO(dados_zip)) as zf:
        for nome in zf.namelist():
            if nome == "manifesto.json":
                continue
            if somente is not None and nome not in somente:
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


def _contar_contas_db(caminho, tabela):
    try:
        con = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True,
                              timeout=3)
        try:
            existe = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name=?", (tabela,)).fetchone()
            if not existe:
                return 0
            return int(con.execute(
                f"SELECT COUNT(*) FROM {tabela}").fetchone()[0])
        finally:
            con.close()
    except Exception:
        return 0


def _contar_sessoes_painel():
    """Sessoes vinculado/legado validas (login so legado tambem conta
    como estado real: sem isso o backup era recusado como 'vazio')."""
    caminho = STATE / "sessoes-painel.db"
    if not caminho.exists():
        return 0
    try:
        con = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True,
                              timeout=3)
        try:
            existe = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='painel_sessoes'").fetchone()
            if not existe:
                return 0
            return int(con.execute(
                "SELECT COUNT(*) FROM painel_sessoes "
                "WHERE revogada_em IS NULL AND expira_em>?",
                (int(time.time()),)).fetchone()[0])
        finally:
            con.close()
    except Exception:
        return 0


def contas_locais():
    """Quantidade de contas reais no estado local (sem dados pessoais)."""
    return {
        "jogadores": _contar_contas_db(
            STATE / "contas-jogador.db", "contas_jogador"),
        "admins": _contar_contas_db(
            STATE / "admin-contas.db", "admin_usuarios"),
        # Recrutamento: contador BBR-REC nao pode voltar em restart.
        "recrutamento": _contar_contas_db(
            STATE / "recrutamento.db", "recrutamento_candidaturas"),
        "sessoes_painel": _contar_sessoes_painel(),
    }


def _contas_no_zip(dados_zip):
    """Conta jogadores/admins dentro de um snapshot, sem restaurar."""
    total = {"jogadores": 0, "admins": 0, "recrutamento": 0}
    alvos = {"contas-jogador.db": ("jogadores", "contas_jogador"),
             "admin-contas.db": ("admins", "admin_usuarios"),
             "recrutamento.db": ("recrutamento",
                                 "recrutamento_candidaturas")}
    try:
        with zipfile.ZipFile(io.BytesIO(dados_zip)) as zf:
            nomes = set(zf.namelist())
            for arquivo, (chave, tabela) in alvos.items():
                if arquivo not in nomes:
                    continue
                tmp = STATE / f".inspect-{uuid.uuid4().hex}.db"
                try:
                    STATE.mkdir(parents=True, exist_ok=True)
                    tmp.write_bytes(zf.read(arquivo))
                    total[chave] = _contar_contas_db(tmp, tabela)
                finally:
                    tmp.unlink(missing_ok=True)
    except Exception:
        return {"jogadores": 0, "admins": 0, "recrutamento": 0}
    return total


# Tabelas de sessao que a restauracao mescla (banco, tabela).
_TABELAS_SESSAO = (("admin-contas.db", "admin_sessoes"),
                   ("contas-jogador.db", "conta_sessoes"),
                   ("sessoes-painel.db", "painel_sessoes"))


def mesclar_sessoes_zip(dados_zip):
    """Importa sessoes validas do backup para os bancos locais.

    Usado na restauracao quando algum banco de contas faltava: em vez
    de so sobrescrever o banco que faltava, as sessoes ainda validas
    (nao expiradas, nao revogadas) do backup entram nos bancos que ja
    existiam localmente. INSERT OR IGNORE: sessao que ja existe local
    (inclusive revogada localmente) nunca e sobrescrita nem
    ressuscitada pela copia do backup.
    """
    agora = int(time.time())
    mescladas = 0
    with zipfile.ZipFile(io.BytesIO(dados_zip)) as zf:
        nomes = set(zf.namelist())
        for arquivo, tabela in _TABELAS_SESSAO:
            if arquivo not in nomes:
                continue
            destino = STATE / arquivo
            if not destino.exists():
                continue  # banco restaurado inteiro ja traz as sessoes
            tmp = STATE / f".sessoes-{uuid.uuid4().hex}.db"
            try:
                tmp.write_bytes(zf.read(arquivo))
                origem = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True,
                                         timeout=3)
                origem.row_factory = sqlite3.Row
                local = sqlite3.connect(destino, timeout=10)
                try:
                    existe = origem.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name=?", (tabela,)).fetchone()
                    existe_local = local.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name=?", (tabela,)).fetchone()
                    if not existe or not existe_local:
                        continue
                    colunas_origem = [r[1] for r in origem.execute(
                        f"PRAGMA table_info({tabela})")]
                    colunas_local = {r[1] for r in local.execute(
                        f"PRAGMA table_info({tabela})")}
                    colunas = [c for c in colunas_origem
                               if c in colunas_local]
                    if "token_hash" not in colunas:
                        continue
                    linhas = origem.execute(
                        f"SELECT {','.join(colunas)} FROM {tabela} "
                        "WHERE revogada_em IS NULL AND expira_em>?",
                        (agora,)).fetchall()
                    marcadores = ",".join("?" * len(colunas))
                    for linha in linhas:
                        cur = local.execute(
                            f"INSERT OR IGNORE INTO {tabela}"
                            f"({','.join(colunas)}) VALUES({marcadores})",
                            [linha[c] for c in colunas])
                        mescladas += cur.rowcount
                    local.commit()
                finally:
                    origem.close()
                    local.close()
            except Exception:
                continue
            finally:
                tmp.unlink(missing_ok=True)
    return mescladas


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
        contas = contas_locais()
        if not any(contas.values()):
            # Nunca deixar um estado vazio (disco apagado / restore
            # falhou) virar o backup mais recente e esconder o backup
            # bom que ainda tem as contas e as senhas (hash).
            return {"ok": True, "enviado": False,
                    "motivo": "estado sem contas; backup bom preservado",
                    "contas": contas}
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


def _baixar_backups(limite_mensagens=1000):
    """Backups do canal privado, do mais novo ao mais antigo.

    Pagina o historico: com backup a cada poucos minutos, o backup
    bom pode sair das 50 mensagens recentes.
    """
    antes = None
    lidas = 0
    while lidas < limite_mensagens:
        caminho = f"/channels/{_canal()}/messages?limit=100"
        if antes:
            caminho += f"&before={antes}"
        mensagens = _discord("GET", caminho)
        if not mensagens:
            return
        lidas += len(mensagens)
        antes = mensagens[-1].get("id")
        for msg in mensagens:
            if MARCA not in str(msg.get("content", "")):
                continue
            for anexo in msg.get("attachments", []):
                if str(anexo.get("filename", "")).endswith(".bbrbk"):
                    req = urllib.request.Request(
                        anexo["url"],
                        headers={"User-Agent": "BlessBrasilPainel/1.0"})
                    with urllib.request.urlopen(req, timeout=60) as resp:
                        yield resp.read()
        if len(mensagens) < 100:
            return


def _baixar_backup_mais_recente():
    for pacote in _baixar_backups(limite_mensagens=100):
        return pacote
    return None


def _continuar_busca_admins():
    """Thread: segue procurando o backup com admins sem travar boot.

    Se Paulo recuperar a senha antes, a busca ve o admin local e
    nao sobrescreve nada.
    """
    global _busca_admins_ativa
    if _busca_admins_ativa:
        return
    _busca_admins_ativa = True

    def _rodar():
        global _busca_admins_ativa
        try:
            restaurar_se_preciso(_continuacao=True)
        except Exception:
            pass
        finally:
            _busca_admins_ativa = False

    threading.Thread(target=_rodar, daemon=True,
                     name="restaurar-admins").start()


def restaurar_se_preciso(_continuacao=False):
    """Boot: restaura contas que faltam a partir do backup privado.

    Nunca sobrescreve banco de contas que ja existe localmente. Se so
    faltar jogador ou so faltar admin, restaura somente esse banco do
    backup mais novo que o contenha. Backup vazio nunca esconde um
    backup bom mais antigo: o historico do canal e paginado.
    """
    global _restaurado_em, _ultimo_erro
    locais = contas_locais()
    # Recrutamento tambem volta: sem isto, contas restauradas mas
    # recrutamento.db vazio = botao Discord responde "codigo nao
    # encontrado" e o contador BBR-REC volta atras.
    faltando = {chave for chave in ("jogadores", "admins", "recrutamento")
                if not locais.get(chave)}
    if faltando == {"recrutamento"}:
        # Sem candidatura nenhuma nunca: nao varrer o canal a cada
        # boot. Marca a ultima checagem sem resultado por 6h.
        marca = STATE / "recrutamento-restore-check.json"
        try:
            ultimo = int(json.loads(marca.read_text(
                encoding="utf-8")).get("em") or 0)
        except Exception:
            ultimo = 0
        if int(time.time()) - ultimo < 6 * 3600:
            return {"ok": True, "restaurado": False,
                    "motivo": "recrutamento checado recentemente",
                    "contas": locais}
    if not faltando:
        return {"ok": True, "restaurado": False, "motivo": "estado local",
                "contas": locais}
    arquivos_por_conta = {"jogadores": "contas-jogador.db",
                          "admins": "admin-contas.db",
                          "recrutamento": "recrutamento.db"}
    restaurados = []
    ignorados = 0
    try:
        # Teto de boot: cada backup testado custa um PBKDF2 de 310 mil
        # iteracoes; varrer centenas no plano free passava de 15 min e
        # derrubava o deploy. Os backups saem a cada poucos minutos,
        # entao os mais novos bastam; o resto nao bloqueia o painel.
        if _continuacao:
            # Busca longa em segundo plano (porta ja aberta): o
            # backup com o admin pode estar centenas de mensagens
            # atras; parar no teto de boot apagava o login do
            # fundador a cada deploy.
            limite, max_backups = 2000, 500
            prazo = time.time() + 3600
        else:
            limite = 100 if faltando == {"recrutamento"} else 200
            max_backups = 20 if faltando == {"recrutamento"} else 60
            prazo = time.time() + max(30, int(os.environ.get(
                "BLESS_RESTORE_MAX_SEG", "180")))
        testados = 0
        for pacote in _baixar_backups(limite_mensagens=limite):
            if not faltando or testados >= max_backups \
                    or time.time() > prazo:
                break
            testados += 1
            try:
                dados_zip = descriptografar(pacote)
            except Exception:
                ignorados += 1
                continue
            contas = _contas_no_zip(dados_zip)
            uteis = {chave for chave in faltando if contas[chave]}
            if not uteis:
                ignorados += 1
                continue
            if not locais["jogadores"] and not locais["admins"] \
                    and {"jogadores", "admins"} <= uteis:
                # Disco apagado e backup completo: volta tudo.
                restaurados += _restaurar_zip(dados_zip)
            else:
                restaurados += _restaurar_zip(
                    dados_zip,
                    somente={arquivos_por_conta[chave] for chave in uteis})
            # Bancos que ja existiam localmente nao sao sobrescritos,
            # mas recebem as sessoes validas deste backup (deploy nao
            # desloga quem ja estava dentro).
            mesclar_sessoes_zip(dados_zip)
            faltando -= uteis
            locais = contas_locais()
        if not restaurados and faltando == {"recrutamento"}:
            try:
                STATE.mkdir(parents=True, exist_ok=True)
                (STATE / "recrutamento-restore-check.json").write_text(
                    json.dumps({"em": int(time.time())}), encoding="utf-8")
            except Exception:
                pass
        if "admins" in faltando and not _continuacao:
            _continuar_busca_admins()
        if restaurados:
            _restaurado_em = int(time.time())
            _ultimo_erro = ""
            print(f"Persistencia: {len(restaurados)} arquivo(s) "
                  f"restaurado(s) do backup privado "
                  f"({locais['jogadores']} jogador(es), "
                  f"{locais['admins']} admin(s)); contas e senhas "
                  f"preservadas.", flush=True)
            return {"ok": True, "restaurado": True,
                    "arquivos": restaurados, "contas": locais,
                    "ainda_faltando": sorted(faltando),
                    "backups_vazios_ignorados": ignorados}
        return {"ok": True, "restaurado": False,
                "motivo": "sem backup com contas ainda",
                "contas": locais, "ainda_faltando": sorted(faltando),
                "backups_vazios_ignorados": ignorados}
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
            "contas": contas_locais(),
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


def agendar_backup(motivo="conta"):
    """Backup quase imediato apos cadastro/login/senha/APK.

    Sem isso, um deploy/restart do Render minutos depois do cadastro
    restaurava um backup anterior e a conta recem-criada sumia
    (sessao deslogava e a senha era recusada). Debounce de poucos
    segundos para agrupar mudancas seguidas; nunca bloqueia a rota.
    """
    global _backup_agendado
    if os.environ.get("BLESS_BACKUP_ATIVO", "1") == "0":
        return False
    with _trava:
        if _backup_agendado:
            return False
        _backup_agendado = True

    def _enviar():
        global _backup_agendado, _ultimo_erro
        try:
            time.sleep(3)
            enviar_backup(motivo)
        except Exception as exc:
            _ultimo_erro = type(exc).__name__
        finally:
            with _trava:
                _backup_agendado = False

    threading.Thread(target=_enviar, daemon=True,
                     name="persistencia-backup-imediato").start()
    return True


def backup_sincrono(motivo="login"):
    """Backup AGORA, antes de responder o login/logout.

    O agendar_backup (debounce de 3s em thread) e o agendador de
    300s deixavam uma janela: deploy logo apos o login restaurava um
    backup anterior a sessao e deslogava site e painel. Aqui a sessao
    so e entregue ao navegador depois de ja estar no backup privado.
    Se o Discord falhar, registra o erro e devolve False sem quebrar
    o login (o agendador periodico cobre depois); login fica alguns
    segundos mais lento, o que e aceitavel porque login e raro.
    """
    global _ultimo_erro
    if os.environ.get("BLESS_BACKUP_ATIVO", "1") == "0":
        return False
    try:
        resultado = enviar_backup(motivo)
        return bool(resultado.get("enviado"))
    except Exception as exc:
        _ultimo_erro = type(exc).__name__
        print(f"AVISO persistencia: backup sincrono ({motivo}) falhou "
              f"({_ultimo_erro}); login segue e o agendador cobre.",
              flush=True)
        return False
