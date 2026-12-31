#!/usr/bin/env python3
"""Executor de construcao da TILA (ligado com aprovacao do Paulo).

Constroi SOMENTE protocolo aprovado pelo Paulo (a trava fica em
tila.construir). O executor:
  - extrai o pacote da quarentena com seguranca (sem caminho perigoso,
    sem symlink, sem executavel/script, com limite de itens/tamanho);
  - classifica skins, mapas, veiculos, imagens, sons e documentos;
  - corrige/conferi TEXTURAS: pares .dff/.txd, .txd orfao, formato
    conhecido (ETC/DXT/PVR) e plano de conversao para ETC (Mali/POCO);
  - cria DIALOGOS: gera include Pawn em pt-BR (ShowPlayerDialog) a
    partir do pedido, pronto para revisar e compilar em teste;
  - sem pacote na quarentena, constroi a especificacao do pedido
    (skin/mapa/veiculo/predio/casa/textura/dialogo) com checklist;
  - entrega pacote .zip com MANIFESTO.json (SHA-256 de cada arquivo),
    PLANO-INSTALACAO.md e checklist de teste no POCO.

Nunca executa arquivo baixado, nunca instala na cidade/APK e nunca
publica sozinho: instalacao/publicacao continua item a item com o
Paulo, com teste antes e rollback.
"""
import hashlib
import json
import os
import re
import shutil
import time
import unicodedata
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("PAINEL_STATE_DIR", BASE / "estado"))
QUARENTENA = Path(os.environ.get("TILA_QUARENTENA", STATE / "tila-quarentena"))
CONSTRUCOES = Path(os.environ.get("TILA_CONSTRUCOES",
                                  STATE / "tila-construcoes"))
MAX_ITENS = int(os.environ.get("TILA_MAX_ITENS", "2000"))
MAX_TOTAL = int(os.environ.get("TILA_MAX_TOTAL",
                               str(500 * 1024 * 1024)))
BLOQUEADAS = {".exe", ".dll", ".so", ".bat", ".cmd", ".sh", ".ps1",
              ".com", ".msi", ".jar", ".vbs", ".scr"}
CATEGORIAS = {
    "skins_modelos": {".dff"},
    "texturas": {".txd"},
    "mapas_codigo": {".pwn", ".inc", ".map", ".ipl", ".ide"},
    "imagens": {".png", ".jpg", ".jpeg", ".webp", ".bmp"},
    "sons": {".mp3", ".ogg", ".wav"},
    "documentos": {".md", ".txt", ".json"},
    "pacotes": {".zip", ".img"},
}


def _norm(texto):
    t = unicodedata.normalize("NFKD", str(texto or ""))
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def tipo_pedido(pedido):
    t = _norm(pedido)
    for tipo, chaves in (
            ("textura", ("textura", "txd", "preto", "invisivel")),
            ("dialogo", ("dialogo", "menu", "janela")),
            ("skin", ("skin", "roupa", "uniforme", "moletom")),
            ("veiculo", ("veiculo", "carro", "moto", "onibus", "caminhao")),
            ("mapa", ("mapa", "predio", "casa", "sede", "interior",
                      "garagem", "banco", "loja")),
            ("sistema", ("sistema", "comando", "emprego", "organizacao"))):
        if any(k in t for k in chaves):
            return tipo
    return "geral"


def _sha(caminho):
    h = hashlib.sha256()
    with open(caminho, "rb") as f:
        for bloco in iter(lambda: f.read(1024 * 256), b""):
            h.update(bloco)
    return h.hexdigest()


def _seguro(nome):
    partes = Path(nome.replace("\\", "/")).parts
    return bool(partes) and not nome.startswith(("/", "\\")) \
        and ".." not in partes


def _extrair(arquivo, destino):
    """Extrai zip com seguranca. Retorna (extraidos, ignorados)."""
    extraidos, ignorados, total = [], [], 0
    with zipfile.ZipFile(arquivo) as z:
        for info in z.infolist()[:MAX_ITENS]:
            nome = info.filename
            if info.is_dir():
                continue
            modo = (info.external_attr >> 16) & 0o170000
            if not _seguro(nome) or modo == 0o120000 \
                    or Path(nome).suffix.lower() in BLOQUEADAS:
                ignorados.append(nome)
                continue
            total += info.file_size
            if total > MAX_TOTAL:
                ignorados.append(nome + " (limite de tamanho)")
                continue
            alvo = destino / nome
            alvo.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as origem, open(alvo, "wb") as saida:
                shutil.copyfileobj(origem, saida, 1024 * 256)
            extraidos.append(nome)
    return extraidos, ignorados


def relatorio_texturas(arquivos):
    """Conferi/corrige o plano de texturas: pares dff/txd e formato."""
    dffs = {Path(a).stem.lower(): a for a in arquivos
            if a.lower().endswith(".dff")}
    txds = {Path(a).stem.lower(): a for a in arquivos
            if a.lower().endswith(".txd")}
    linhas = ["# Texturas — conferência e correção (Tila)", ""]
    problemas = 0
    for nome in sorted(set(dffs) | set(txds)):
        if nome in dffs and nome not in txds:
            problemas += 1
            linhas.append(f"- ⚠️ `{dffs[nome]}` sem `.txd` do mesmo nome: "
                          "modelo nasce sem textura/preto. Correção: "
                          "incluir o `.txd` par ou apontar textura "
                          "existente do cache antes de instalar.")
        elif nome in txds and nome not in dffs:
            linhas.append(f"- ℹ️ `{txds[nome]}` sem `.dff` par: textura "
                          "avulsa, só entra se algum modelo a usar.")
        else:
            linhas.append(f"- ✅ par completo `{nome}.dff` + `{nome}.txd`")
    if not dffs and not txds:
        linhas.append("- Nenhum `.dff/.txd` no pacote.")
    linhas += ["",
               "Formato no aparelho: o cache Bless usa **ETC** "
               "(Mali-G57 do POCO). Textura DXT/PVR pode nascer preta "
               "ou derrubar; converter para ETC com ferramenta de "
               "textura (nunca só renomear) e testar no POCO antes "
               "de publicar. Banco de textura inexistente no cache "
               "deve ser pulado pelo cliente, não forçado.",
               f"\nProblemas de par encontrados: **{problemas}**"]
    return "\n".join(linhas) + "\n", problemas


def gerar_dialogo(codigo, pedido):
    """Include Pawn de dialogo em pt-BR gerado a partir do pedido."""
    titulo = re.sub(r"\s+", " ", str(pedido or "Bless Brasil"))[:60]
    titulo = titulo.replace('"', "'").replace("\\", "/")
    ident = re.sub(r"[^A-Z0-9]", "_", codigo.upper())
    return f'''// Dialogo gerado pela TILA ({codigo}) - revisar e compilar em teste.
// Nada aqui entra na cidade oficial sem aprovacao do Paulo e teste no POCO.
#if defined _tila_dialogo_{ident}
    #endinput
#endif
#define _tila_dialogo_{ident}

#define DIALOG_TILA_{ident} (9400)

stock Tila_MostrarDialogo_{ident}(playerid)
{{
    ShowPlayerDialog(playerid, DIALOG_TILA_{ident}, DIALOG_STYLE_MSGBOX,
        "{{FFD700}}Bless Brasil{{FFFFFF}} - {titulo}",
        "{{FFFFFF}}Pedido: {titulo}\\n\\n"
        "Escolha uma opcao abaixo. Tudo em portugues, sem senha aqui.",
        "Confirmar", "Voltar");
    return 1;
}}

// Ligar no OnDialogResponse da gamemode de TESTE:
// if (dialogid == DIALOG_TILA_{ident}) {{
//     if (!response) return 1; // Voltou, sem fazer nada
//     SendClientMessage(playerid, 0xFFD700FF,
//         "[Bless] Confirmado. Protocolo {codigo}.");
//     return 1;
// }}
'''


def _especificacao(codigo, pedido, tipo):
    return f"""# Especificação de construção — {codigo}

Pedido do Paulo: {pedido}
Tipo detectado: **{tipo}**

## O que construir
- Adaptar a ideia com identidade Bless Brasil (roxo/dourado), sem
  copiar código, arte, mapa ou marca de outro projeto.
- Tudo em português do Brasil, erro visível na tela e protocolo.
- Leve para o POCO C71 (4 GB, Mali-G57): textura ETC, poucos objetos
  por área e distância de stream curta.

## Checklist antes de instalar
- [ ] Direitos/licença conferidos e registrados no protocolo
- [ ] Compilou sem erro na gamemode de teste
- [ ] Testado no POCO (entrar, usar, sair) sem queda nem tela preta
- [ ] Rollback guardado
- [ ] Paulo aprovou a instalação item a item
"""


def construir(reg):
    """Callback tila.CONSTRUIR: constroi pacote do protocolo aprovado."""
    codigo = str(reg.get("codigo") or "BBR-TILA-000000")
    pedido = str(reg.get("pedido") or "")
    tipo = tipo_pedido(pedido)
    destino = CONSTRUCOES / codigo
    if destino.exists():
        shutil.rmtree(destino)
    (destino / "arquivos").mkdir(parents=True)
    extraidos, ignorados = [], []
    m = re.search(r"quarentena (\S+)", reg.get("detalhe") or "")
    arquivo = QUARENTENA / m.group(1) if m else None
    if arquivo and arquivo.exists() and arquivo.suffix.lower() == ".zip":
        extraidos, ignorados = _extrair(arquivo, destino / "arquivos")
    elif arquivo and arquivo.exists() \
            and arquivo.suffix.lower() not in BLOQUEADAS:
        shutil.copy2(arquivo, destino / "arquivos" / arquivo.name)
        extraidos = [arquivo.name]
    arquivos = sorted(str(p.relative_to(destino / "arquivos"))
                      for p in (destino / "arquivos").rglob("*")
                      if p.is_file())
    categorias = {nome: [a for a in arquivos
                         if Path(a).suffix.lower() in exts]
                  for nome, exts in CATEGORIAS.items()}
    texto_tex, problemas_tex = relatorio_texturas(arquivos)
    (destino / "TEXTURAS.md").write_text(texto_tex, encoding="utf-8")
    (destino / "dialogos").mkdir(exist_ok=True)
    (destino / "dialogos" / "dialogo_bless.inc").write_text(
        gerar_dialogo(codigo, pedido), encoding="utf-8")
    (destino / "ESPECIFICACAO.md").write_text(
        _especificacao(codigo, pedido, tipo), encoding="utf-8")
    (destino / "PLANO-INSTALACAO.md").write_text(
        f"# Plano de instalação — {codigo}\n\n"
        f"Pedido: {pedido}\nTipo: {tipo}\n\n"
        "1. Conferir MANIFESTO.json e TEXTURAS.md.\n"
        "2. Instalar primeiro na gamemode/servidor de TESTE, com "
        "backup/rollback.\n"
        "3. Compilar sem erro e testar no POCO (entrar, usar, sair).\n"
        "4. Só com aprovação do Paulo, item a item, vai para a "
        "cidade oficial/APK por atualização direta.\n"
        "5. Se cair: rollback imediato e protocolo com o erro.\n",
        encoding="utf-8")
    manifesto = {
        "protocolo": codigo, "pedido": pedido[:300], "tipo": tipo,
        "direitos": reg.get("direitos"), "construido_em": int(time.time()),
        "executor": "tila_executor", "publicado": False,
        "arquivos": [{"caminho": a, "bytes":
                      (destino / "arquivos" / a).stat().st_size,
                      "sha256": _sha(destino / "arquivos" / a)}
                     for a in arquivos],
        "categorias": {k: len(v) for k, v in categorias.items() if v},
        "ignorados": ignorados[:50],
        "problemas_textura": problemas_tex,
    }
    (destino / "MANIFESTO.json").write_text(
        json.dumps(manifesto, ensure_ascii=False, indent=2),
        encoding="utf-8")
    pacote = CONSTRUCOES / f"{codigo}-construcao.zip"
    with zipfile.ZipFile(pacote, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(destino.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(destino))
    resumo_cats = ", ".join(f"{k}={len(v)}" for k, v in categorias.items()
                            if v) or "especificação do pedido"
    return (f"pacote {pacote.name} ({pacote.stat().st_size} bytes, "
            f"sha256 {_sha(pacote)[:16]}…); tipo {tipo}; "
            f"{len(arquivos)} arquivos ({resumo_cats}); "
            f"{len(ignorados)} ignorados por segurança; "
            f"texturas conferidas ({problemas_tex} problema(s) de par, "
            "ver TEXTURAS.md); diálogo Pawn gerado em "
            "dialogos/dialogo_bless.inc; manifesto e plano de "
            "instalação dentro do pacote. Nada instalado/publicado.")
