"""Cadastro + RG com foto Bless Brasil + liberação geral.

Regra do Paulo (2026-12-31): em todos os sistemas (jogo, Discord e site)
o player só tem liberação geral se fizer o cadastro completo, com foto e
documentos. O RG é *fictício do personagem*, com identificação Bless
Brasil — nunca foto/número de documento real.

Fluxo:
  sem_cadastro -> aguardando_foto -> aguardando_aprovacao -> liberado
                                                    -> recusado (corrige e volta)
  liberado -> suspenso (staff) -> liberado

Checklist da liberação geral (tudo vinculado pelo mesmo nick):
  1. nick Nome_Sobrenome
  2. Discord vinculado
  3. conta no site criada (senha só da pessoa, nunca aqui)
  4. foto do personagem (avatar/skin ou imagem enviada; EXIF removido)
  5. documentos fictícios emitidos (RG/CPF Bless)
  6. aprovação da staff (abaixo do cargo de quem aprova; fundador decide)

Sem liberação, o player só acessa: cadastro, suporte/ticket, tutoriais
e avisos. Todo o resto (jogo, canais internos, recrutamento, banco,
loja, celular social, lives) fica fechado até liberar.

Somente biblioteca padrão + Pillow opcional para desenhar o cartão.
"""
import hashlib
import io
import os
import re
import sqlite3
import time

BASE = os.path.dirname(os.path.abspath(__file__))
# No painel, estado vive em PAINEL_STATE_DIR (backup privado cobre).
STATE = os.environ.get("PAINEL_STATE_DIR") or os.path.join(BASE, "estado")
DB_PADRAO = os.environ.get("BLESS_CADASTRO_RG_DB",
                           os.path.join(STATE, "cadastro-rg.db"))
FOTOS_DIR = os.environ.get("BLESS_CADASTRO_FOTOS",
                           os.path.join(STATE, "cadastro-rg-fotos"))

NICK_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{1,15}_[A-Za-z][A-Za-z0-9]{1,15}$")
# dado real nunca entra no cadastro
SEGREDO_RE = re.compile(
    r"(senha|password|token|codigo de verificacao|\b\d{3}\.\d{3}\.\d{3}-\d{2}\b"
    r"|\b\d{2}\.\d{3}\.\d{3}-\d\b)", re.I)

SISTEMAS = ("jogo", "discord", "site", "apk", "recrutamento",
            "banco", "loja", "celular_social", "lives", "organizacao")
# sempre abertos, mesmo sem liberação (para a pessoa conseguir se cadastrar)
SEMPRE_ABERTO = ("cadastro", "suporte", "ticket", "tutorial", "avisos")

ESTADOS = ("sem_cadastro", "aguardando_foto", "aguardando_aprovacao",
           "liberado", "recusado", "suspenso")


class ErroCadastro(Exception):
    pass


def _con(db=None):
    caminho = db or DB_PADRAO
    if caminho != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(caminho)), exist_ok=True)
    con = sqlite3.connect(caminho)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS cadastro_rg(
      nick TEXT PRIMARY KEY COLLATE NOCASE,
      discord_user_id TEXT DEFAULT '',
      conta_site INTEGER DEFAULT 0,
      foto_tipo TEXT DEFAULT '',          -- avatar | skin | enviada
      foto_hash TEXT DEFAULT '',
      foto_caminho TEXT DEFAULT '',
      rg_numero TEXT DEFAULT '',
      cpf_numero TEXT DEFAULT '',
      protocolo TEXT DEFAULT '',
      estado TEXT DEFAULT 'sem_cadastro',
      motivo TEXT DEFAULT '',
      aprovado_por TEXT DEFAULT '',
      criado_em REAL, atualizado_em REAL);
    CREATE TABLE IF NOT EXISTS cadastro_contador(
      id INTEGER PRIMARY KEY CHECK(id=1), ultimo INTEGER DEFAULT 0);
    INSERT OR IGNORE INTO cadastro_contador(id,ultimo) VALUES(1,0);
    CREATE TABLE IF NOT EXISTS cadastro_auditoria(
      protocolo TEXT, nick TEXT, acao TEXT, quem TEXT,
      detalhe TEXT, criado_em REAL);
    """)
    return con


def _protocolo(con):
    con.execute("UPDATE cadastro_contador SET ultimo=ultimo+1 WHERE id=1")
    n = con.execute("SELECT ultimo FROM cadastro_contador WHERE id=1").fetchone()[0]
    return f"BBR-RG-{n:06d}"


def _auditar(con, protocolo, nick, acao, quem, detalhe=""):
    con.execute("INSERT INTO cadastro_auditoria VALUES(?,?,?,?,?,?)",
                (protocolo, nick, acao, quem, detalhe[:200], time.time()))


def _numero_ficticio(nick, tipo):
    h = hashlib.sha256(f"BLESS-{tipo}:{nick.lower()}".encode()).hexdigest()
    d = "".join(c for c in h if c.isdigit()).ljust(11, "7")
    if tipo == "RG":
        return f"BBR {d[:2]}.{d[2:5]}.{d[5:8]}-{d[8]}"
    return f"BBR {d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:11]}"


def _linha(con, nick):
    return con.execute("SELECT * FROM cadastro_rg WHERE nick=? COLLATE NOCASE",
                       (nick,)).fetchone()


def _checklist(row):
    if row is None:
        return {"nick": False, "discord": False, "site": False,
                "foto": False, "documentos": False, "aprovacao": False}
    return {
        "nick": bool(NICK_RE.match(row["nick"])),
        "discord": bool(row["discord_user_id"]),
        "site": bool(row["conta_site"]),
        "foto": bool(row["foto_hash"]),
        "documentos": bool(row["rg_numero"] and row["cpf_numero"]),
        "aprovacao": row["estado"] == "liberado",
    }


def _estado_pelo_checklist(row):
    if row["estado"] in ("liberado", "suspenso", "recusado"):
        return row["estado"]
    c = _checklist(row)
    if not (c["discord"] and c["site"]):
        return "sem_cadastro"
    if not c["foto"]:
        return "aguardando_foto"
    return "aguardando_aprovacao"


def iniciar_cadastro(nick, discord_user_id="", conta_site=False, db=None):
    """Passo 1: registra o personagem vinculado jogo+Discord+site."""
    if not NICK_RE.match(nick or ""):
        raise ErroCadastro("Nick precisa ser Nome_Sobrenome (ex.: Joao_Silva).")
    con = _con(db)
    try:
        row = _linha(con, nick)
        agora = time.time()
        if row is None:
            proto = _protocolo(con)
            con.execute(
                "INSERT INTO cadastro_rg(nick,discord_user_id,conta_site,"
                "rg_numero,cpf_numero,protocolo,estado,criado_em,atualizado_em)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (nick, str(discord_user_id or ""), 1 if conta_site else 0,
                 _numero_ficticio(nick, "RG"), _numero_ficticio(nick, "CPF"),
                 proto, "sem_cadastro", agora, agora))
            _auditar(con, proto, nick, "iniciar", nick,
                     "cadastro vinculado jogo/Discord/site")
        else:
            proto = row["protocolo"]
            con.execute(
                "UPDATE cadastro_rg SET discord_user_id=?, conta_site=?,"
                " atualizado_em=? WHERE nick=? COLLATE NOCASE",
                (str(discord_user_id or row["discord_user_id"]),
                 1 if (conta_site or row["conta_site"]) else 0, agora, nick))
            _auditar(con, proto, nick, "atualizar_vinculo", nick)
        row = _linha(con, nick)
        estado = _estado_pelo_checklist(row)
        con.execute("UPDATE cadastro_rg SET estado=? WHERE nick=? COLLATE NOCASE",
                    (estado, nick))
        con.commit()
        return status(nick, db=db)
    finally:
        con.close()


def registrar_foto(nick, tipo="avatar", imagem_bytes=None, db=None):
    """Passo 2: foto do personagem.

    tipo: avatar (gerado das iniciais), skin (foto do boneco no jogo) ou
    enviada (imagem do player). Imagem enviada é reaberta, sem EXIF,
    reduzida e guardada pelo hash — foto de documento real é recusada
    na instrução e na aprovação da staff; aqui nunca pedimos RG real.
    """
    if tipo not in ("avatar", "skin", "enviada"):
        raise ErroCadastro("Tipo de foto inválido: avatar, skin ou enviada.")
    con = _con(db)
    try:
        row = _linha(con, nick)
        if row is None:
            raise ErroCadastro("Faça o cadastro primeiro (passo 1).")
        if tipo == "enviada":
            if not imagem_bytes:
                raise ErroCadastro("Envie a imagem da foto do personagem.")
            dados = _limpar_imagem(imagem_bytes)
        else:
            dados = _avatar_png(nick)
        foto_hash = hashlib.sha256(dados).hexdigest()
        os.makedirs(FOTOS_DIR, exist_ok=True)
        caminho = os.path.join(FOTOS_DIR, f"{nick.lower()}-{foto_hash[:12]}.png")
        with open(caminho, "wb") as f:
            f.write(dados)
        con.execute(
            "UPDATE cadastro_rg SET foto_tipo=?, foto_hash=?, foto_caminho=?,"
            " estado=CASE WHEN estado='recusado' THEN 'aguardando_aprovacao'"
            " ELSE estado END, atualizado_em=? WHERE nick=? COLLATE NOCASE",
            (tipo, foto_hash, caminho, time.time(), nick))
        _auditar(con, row["protocolo"], nick, "foto", nick, tipo)
        row = _linha(con, nick)
        estado = _estado_pelo_checklist(row)
        con.execute("UPDATE cadastro_rg SET estado=? WHERE nick=? COLLATE NOCASE",
                    (estado, nick))
        con.commit()
        return status(nick, db=db)
    finally:
        con.close()


def _limpar_imagem(dados):
    try:
        from PIL import Image
    except ImportError:
        raise ErroCadastro("Foto enviada indisponível; use avatar ou skin.")
    try:
        img = Image.open(io.BytesIO(dados)).convert("RGB")
    except Exception:
        raise ErroCadastro("Arquivo não é uma imagem válida.")
    if img.width < 96 or img.height < 96:
        raise ErroCadastro("Foto muito pequena; envie pelo menos 96x96.")
    img.thumbnail((512, 512))
    saida = io.BytesIO()
    img.save(saida, "PNG")  # re-salvar remove EXIF/localização
    return saida.getvalue()


def _avatar_png(nick):
    """Foto gerada: iniciais do personagem no padrão roxo/dourado Bless."""
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (512, 640), (43, 16, 85))
    d = ImageDraw.Draw(img)
    d.ellipse([106, 70, 406, 370], fill=(212, 175, 55))
    d.ellipse([156, 380, 356, 580], fill=(212, 175, 55))
    iniciais = "".join(p[0] for p in nick.split("_")[:2]).upper()
    fonte = _fonte(150)
    caixa = d.textbbox((0, 0), iniciais, font=fonte)
    d.text(((512 - (caixa[2] - caixa[0])) / 2, 150), iniciais,
           font=fonte, fill=(43, 16, 85))
    saida = io.BytesIO()
    img.save(saida, "PNG")
    return saida.getvalue()


def _fonte(tamanho, negrito=False):
    from PIL import ImageFont
    candidatos = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if negrito
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf" if negrito
        else "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    ]
    for c in candidatos:
        if os.path.exists(c):
            return ImageFont.truetype(c, tamanho)
    return ImageFont.load_default()


def decidir(nick, aprovar, quem, nivel_quem=0, nivel_alvo=0, motivo="", db=None):
    """Passo 3: staff aprova/recusa. Só abaixo do cargo; fundador decide."""
    if SEGREDO_RE.search(motivo or ""):
        raise ErroCadastro("Motivo com dado real/senha não é aceito.")
    if nivel_quem <= nivel_alvo and nivel_quem < 6:
        raise ErroCadastro("Só aprova quem está acima do cargo do player.")
    con = _con(db)
    try:
        row = _linha(con, nick)
        if row is None:
            raise ErroCadastro("Cadastro não encontrado.")
        if aprovar:
            c = _checklist(row)
            faltando = [k for k, v in c.items() if not v and k != "aprovacao"]
            if faltando:
                raise ErroCadastro("Cadastro incompleto, falta: "
                                   + ", ".join(faltando))
            estado = "liberado"
        else:
            if not (motivo or "").strip():
                raise ErroCadastro("Recusa precisa de motivo para corrigir.")
            estado = "recusado"
        con.execute(
            "UPDATE cadastro_rg SET estado=?, motivo=?, aprovado_por=?,"
            " atualizado_em=? WHERE nick=? COLLATE NOCASE",
            (estado, motivo[:200], quem, time.time(), nick))
        _auditar(con, row["protocolo"], nick,
                 "aprovar" if aprovar else "recusar", quem, motivo)
        con.commit()
        return status(nick, db=db)
    finally:
        con.close()


def suspender(nick, quem, motivo, db=None):
    con = _con(db)
    try:
        row = _linha(con, nick)
        if row is None:
            raise ErroCadastro("Cadastro não encontrado.")
        con.execute("UPDATE cadastro_rg SET estado='suspenso', motivo=?,"
                    " atualizado_em=? WHERE nick=? COLLATE NOCASE",
                    (motivo[:200], time.time(), nick))
        _auditar(con, row["protocolo"], nick, "suspender", quem, motivo)
        con.commit()
        return status(nick, db=db)
    finally:
        con.close()


def status(nick, db=None):
    con = _con(db)
    try:
        row = _linha(con, nick)
        if row is None:
            return {"nick": nick, "estado": "sem_cadastro", "liberado": False,
                    "checklist": _checklist(None), "protocolo": "",
                    "proximo_passo": "Fazer o cadastro (Discord + site + nick)."}
        c = _checklist(row)
        passos = {
            "sem_cadastro": "Vincular Discord e criar conta no site.",
            "aguardando_foto": "Enviar a foto do personagem.",
            "aguardando_aprovacao": "Aguardar aprovação da staff.",
            "liberado": "Liberação geral ativa em jogo, Discord e site.",
            "recusado": f"Corrigir e reenviar: {row['motivo']}",
            "suspenso": f"Suspenso: {row['motivo']}",
        }
        return {
            "nick": row["nick"], "estado": row["estado"],
            "liberado": row["estado"] == "liberado",
            "checklist": c, "protocolo": row["protocolo"],
            "rg": row["rg_numero"], "cpf": row["cpf_numero"],
            "foto_tipo": row["foto_tipo"],
            "discord_vinculado": bool(row["discord_user_id"]),
            "conta_site": bool(row["conta_site"]),
            "aprovado_por": row["aprovado_por"], "motivo": row["motivo"],
            "proximo_passo": passos.get(row["estado"], ""),
        }
    finally:
        con.close()


def liberacao_geral(nick, sistema, db=None):
    """Porta única para jogo/Discord/site: liberado ou só o básico."""
    sistema = (sistema or "").lower()
    if sistema in SEMPRE_ABERTO:
        return {"permitido": True, "sistema": sistema,
                "motivo": "Área de cadastro/suporte sempre aberta."}
    st = status(nick, db=db)
    if st["liberado"]:
        return {"permitido": True, "sistema": sistema,
                "motivo": "Cadastro completo aprovado.",
                "protocolo": st["protocolo"]}
    return {"permitido": False, "sistema": sistema,
            "motivo": "Sem liberação geral: " + st["proximo_passo"],
            "estado": st["estado"], "checklist": st["checklist"],
            "protocolo": st["protocolo"]}


def gerar_cartao_rg(nick, destino=None, db=None):
    """Cartão de identidade Bless Brasil com foto — documento fictício."""
    from PIL import Image, ImageDraw
    st = status(nick, db=db)
    if not st["protocolo"]:
        raise ErroCadastro("Sem cadastro, sem RG.")
    L, A = 1012, 638
    img = Image.new("RGB", (L, A), (245, 240, 255))
    d = ImageDraw.Draw(img)
    roxo, dourado = (43, 16, 85), (212, 175, 55)
    d.rectangle([0, 0, L, 120], fill=roxo)
    d.rectangle([0, 120, L, 132], fill=dourado)
    d.text((36, 22), "BLESS BRASIL", font=_fonte(52, True), fill=dourado)
    d.text((36, 82), "IDENTIDADE DO PERSONAGEM  •  DOCUMENTO FICTÍCIO",
           font=_fonte(24, True), fill=(255, 255, 255))
    # foto
    foto = None
    con = _con(db)
    try:
        row = _linha(con, nick)
        foto_caminho = row["foto_caminho"] if row else ""
    finally:
        con.close()
    if foto_caminho and os.path.exists(foto_caminho):
        foto = Image.open(foto_caminho).convert("RGB")
    else:
        foto = Image.open(io.BytesIO(_avatar_png(nick))).convert("RGB")
    foto = foto.resize((300, 375))
    img.paste(foto, (36, 160))
    d.rectangle([36, 160, 336, 535], outline=dourado, width=6)
    x = 380
    linhas = [
        ("NOME DO PERSONAGEM", st["nick"].replace("_", " ").upper()),
        ("NICK (JOGO / DISCORD / SITE)", st["nick"]),
        ("RG BLESS", st["rg"]),
        ("CPF BLESS", st["cpf"]),
        ("PROTOCOLO", st["protocolo"]),
        ("SITUAÇÃO", "LIBERADO" if st["liberado"] else st["estado"].upper()),
    ]
    y = 165
    for rotulo, valor in linhas:
        d.text((x, y), rotulo, font=_fonte(22, True), fill=roxo)
        d.text((x, y + 26), valor, font=_fonte(30, True), fill=(20, 20, 30))
        y += 68
    # faixa de conferência (não é código de barras oficial)
    bx = 380
    for i, ch in enumerate(st["protocolo"] * 3):
        w = 3 + (ord(ch) % 5)
        if i % 2 == 0:
            d.rectangle([bx, 575, bx + w, 605], fill=(20, 20, 30))
        bx += w + 3
    d.text((36, 545), "Só na cidade Bless Brasil",
           font=_fonte(22, True), fill=roxo)
    d.text((36, 575), "Não é documento real",
           font=_fonte(22, True), fill=roxo)
    destino = destino or os.path.join(
        BASE, "exemplos", f"rg-bless-{nick.lower()}.png")
    os.makedirs(os.path.dirname(os.path.abspath(destino)), exist_ok=True)
    img.save(destino, "PNG")
    return destino


def texto_status(nick, db=None):
    st = status(nick, db=db)
    c = st["checklist"]
    marca = lambda ok: "✅" if ok else "⬜"
    return (
        f"🪪 **Cadastro Bless Brasil — {st['nick']}**\n"
        f"Protocolo: `{st['protocolo'] or '—'}` · Estado: **{st['estado']}**\n"
        f"{marca(c['nick'])} Nick Nome_Sobrenome\n"
        f"{marca(c['discord'])} Discord vinculado\n"
        f"{marca(c['site'])} Conta no site (mesma senha do jogo)\n"
        f"{marca(c['foto'])} Foto do personagem\n"
        f"{marca(c['documentos'])} RG/CPF fictícios Bless\n"
        f"{marca(c['aprovacao'])} Aprovação da staff\n"
        f"➡️ {st['proximo_passo']}\n"
        "Sem liberação geral, só cadastro, suporte e tutoriais ficam abertos. "
        "Nunca envie foto ou número de documento real."
    )


def cartao_bytes(nick, db=None):
    """PNG do cartao RG para a rota do painel (sem arquivo temporario
    publico: grava so dentro do estado e devolve os bytes)."""
    destino = os.path.join(FOTOS_DIR, f"cartao-{nick.lower()}.png")
    gerar_cartao_rg(nick, destino=destino, db=db)
    with open(destino, "rb") as f:
        return f.read()


def listar(estado=None, db=None):
    """Fila da staff no painel: cadastros por estado (padrao pendentes)."""
    con = _con(db)
    try:
        if estado:
            rows = con.execute(
                "SELECT nick FROM cadastro_rg WHERE estado=? "
                "ORDER BY atualizado_em", (estado,)).fetchall()
        else:
            rows = con.execute(
                "SELECT nick FROM cadastro_rg WHERE estado IN "
                "('aguardando_aprovacao','aguardando_foto','recusado') "
                "ORDER BY atualizado_em").fetchall()
        nicks = [r["nick"] for r in rows]
        contagens = {r["estado"]: r["n"] for r in con.execute(
            "SELECT estado, COUNT(*) n FROM cadastro_rg GROUP BY estado")}
    finally:
        con.close()
    return {"cadastros": [status(n, db=db) for n in nicks],
            "contagens": contagens}
