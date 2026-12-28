#!/usr/bin/env python3
"""Pix direto (BR Code estatico) - Bless Brasil.

Gera o Pix copia-e-cola (EMVCo/BR Code) na chave direta do Paulo, com
valor exato e o codigo do pedido no txid e na descricao, para ele
identificar o pagamento no banco e confirmar manualmente no painel.
Sem provedor, sem Mercado Pago, sem Stone: comprovante nao libera e a
liberacao continua dependendo da confirmacao do fundador.

Tambem gera a imagem PNG do QR Code somente com a biblioteca padrao
(codificador QR byte-mode, ECC M, versoes 1-10), servida pelo proprio
backend - o payload (que contem a chave Pix) nunca vai para servico
externo de QR.
"""
import re
import struct
import unicodedata
import zlib

GUI_PIX = "br.gov.bcb.pix"


def _sem_acento(texto, limite):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^A-Za-z0-9 ]", " ", texto)
    texto = re.sub(r"\s+", " ", texto).strip().upper()
    return texto[:limite] or "BLESS BRASIL"


def _campo(tag, valor):
    valor = str(valor)
    if len(valor) > 99:
        raise ValueError("campo Pix longo demais")
    return f"{tag}{len(valor):02d}{valor}"


def crc16_ccitt(texto):
    crc = 0xFFFF
    for byte in texto.encode("ascii"):
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return f"{crc:04X}"


def txid_do_pedido(pedido_id):
    """txid Pix: somente letras/numeros, ate 25 caracteres."""
    txid = re.sub(r"[^A-Za-z0-9]", "", str(pedido_id or ""))[:25]
    if not txid:
        raise ValueError("pedido sem txid valido")
    return txid


def gerar_payload(chave, recebedor, cidade, valor_centavos, pedido_id,
                  descricao=""):
    chave = str(chave or "").strip()
    if not chave or len(chave) > 77:
        raise ValueError("chave Pix invalida")
    if not isinstance(valor_centavos, int) or valor_centavos <= 0:
        raise ValueError("valor Pix invalido")
    descricao = _sem_acento(descricao or f"Bless Brasil {pedido_id}", 40)
    conta = _campo("00", GUI_PIX) + _campo("01", chave) + _campo("02", descricao)
    payload = (
        _campo("00", "01")            # formato EMV
        + _campo("01", "11")          # estatico (reutilizavel por pedido)
        + _campo("26", conta)         # conta Pix
        + _campo("52", "0000")        # categoria
        + _campo("53", "986")         # moeda BRL
        + _campo("54", f"{valor_centavos / 100:.2f}")  # valor exato
        + _campo("58", "BR")
        + _campo("59", _sem_acento(recebedor, 25))
        + _campo("60", _sem_acento(cidade, 15))
        + _campo("62", _campo("05", txid_do_pedido(pedido_id)))
        + "6304"
    )
    return payload + crc16_ccitt(payload)


# ---------------- QR Code (byte mode, ECC M, versoes 1-10) ----------------
# (codewords ECC por bloco, [(qtd blocos, codewords de dados por bloco), ...])
_ECC_M = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]),
    4: (18, [(2, 32)]), 5: (24, [(2, 43)]), 6: (16, [(4, 27)]),
    7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]),
    9: (22, [(3, 36), (2, 37)]), 10: (26, [(4, 43), (1, 44)]),
}
_ALINHAMENTO = {
    1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
    7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50],
}
_RESTO_BITS = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0}

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a, b):
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_divisor(grau):
    resultado = [0] * (grau - 1) + [1]
    raiz = 1
    for _ in range(grau):
        for j in range(len(resultado)):
            resultado[j] = _gf_mul(resultado[j], raiz)
            if j + 1 < len(resultado):
                resultado[j] ^= resultado[j + 1]
        raiz = _gf_mul(raiz, 0x02)
    return resultado


def _rs_resto(dados, divisor):
    resto = [0] * len(divisor)
    for byte in dados:
        fator = byte ^ resto.pop(0)
        resto.append(0)
        for i, coef in enumerate(divisor):
            resto[i] ^= _gf_mul(coef, fator)
    return resto


def _bits(valor, quantidade):
    return [(valor >> (quantidade - 1 - i)) & 1 for i in range(quantidade)]


def _codewords(texto):
    dados = texto.encode("utf-8")
    for versao in range(1, 11):
        ecc_por_bloco, grupos = _ECC_M[versao]
        capacidade = sum(qtd * tam for qtd, tam in grupos)
        contagem_bits = 8 if versao <= 9 else 16
        if 4 + contagem_bits + 8 * len(dados) <= capacidade * 8:
            break
    else:
        raise ValueError("payload longo demais para o QR")
    bits = _bits(0b0100, 4) + _bits(len(dados), contagem_bits)
    for byte in dados:
        bits += _bits(byte, 8)
    bits += [0] * min(4, capacidade * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    bytes_dados = []
    for i in range(0, len(bits), 8):
        byte = 0
        for bit in bits[i:i + 8]:
            byte = (byte << 1) | bit
        bytes_dados.append(byte)
    preenchimento = [0xEC, 0x11]
    i = 0
    while len(bytes_dados) < capacidade:
        bytes_dados.append(preenchimento[i % 2])
        i += 1
    blocos, pos = [], 0
    divisor = _rs_divisor(ecc_por_bloco)
    for qtd, tam in grupos:
        for _ in range(qtd):
            bloco = bytes_dados[pos:pos + tam]
            pos += tam
            blocos.append((bloco, _rs_resto(bloco, divisor)))
    resultado = []
    for i in range(max(len(b[0]) for b in blocos)):
        for bloco, _ in blocos:
            if i < len(bloco):
                resultado.append(bloco[i])
    for i in range(ecc_por_bloco):
        for _, ecc in blocos:
            resultado.append(ecc[i])
    bits_final = []
    for byte in resultado:
        bits_final += _bits(byte, 8)
    bits_final += [0] * _RESTO_BITS[versao]
    return versao, bits_final


def _matriz_qr(texto):
    versao, bits = _codewords(texto)
    tamanho = versao * 4 + 17
    modulos = [[None] * tamanho for _ in range(tamanho)]

    def definir(x, y, valor):
        if 0 <= x < tamanho and 0 <= y < tamanho:
            modulos[y][x] = valor

    # Padroes de localizacao + separadores
    for cx, cy in ((3, 3), (tamanho - 4, 3), (3, tamanho - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                distancia = max(abs(dx), abs(dy))
                definir(cx + dx, cy + dy, 1 if distancia != 2 and distancia != 4 else 0)
    # Padroes de alinhamento
    centros = _ALINHAMENTO[versao]
    for cy in centros:
        for cx in centros:
            if modulos[cy][cx] is not None:
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    definir(cx + dx, cy + dy,
                            1 if max(abs(dx), abs(dy)) != 1 else 0)
    # Temporizacao
    for i in range(tamanho):
        if modulos[6][i] is None:
            modulos[6][i] = 1 if i % 2 == 0 else 0
        if modulos[i][6] is None:
            modulos[i][6] = 1 if i % 2 == 0 else 0
    # Reserva formato/versao
    for i in range(9):
        if modulos[8][i] is None:
            modulos[8][i] = 0
        if modulos[i][8] is None:
            modulos[i][8] = 0
    for i in range(8):
        if modulos[8][tamanho - 1 - i] is None:
            modulos[8][tamanho - 1 - i] = 0
        if modulos[tamanho - 1 - i][8] is None:
            modulos[tamanho - 1 - i][8] = 0
    modulos[tamanho - 8][8] = 1  # modulo escuro
    if versao >= 7:
        for i in range(6):
            for j in range(3):
                modulos[i][tamanho - 11 + j] = 0
                modulos[tamanho - 11 + j][i] = 0
    # Dados em zigue-zague, mascara 0 ((linha+coluna) par)
    indice = 0
    coluna = tamanho - 1
    subindo = True
    while coluna > 0:
        if coluna == 6:
            coluna -= 1
        linhas = range(tamanho - 1, -1, -1) if subindo else range(tamanho)
        for y in linhas:
            for x in (coluna, coluna - 1):
                if modulos[y][x] is None:
                    bit = bits[indice] if indice < len(bits) else 0
                    indice += 1
                    if (y + x) % 2 == 0:
                        bit ^= 1
                    modulos[y][x] = bit
        coluna -= 2
        subindo = not subindo
    # Informacao de formato: ECC M (00) + mascara 0
    dados_formato = 0
    resto = dados_formato
    for _ in range(10):
        resto = (resto << 1) ^ ((resto >> 9) * 0x537)
    formato = ((dados_formato << 10) | resto) ^ 0x5412
    for i in range(6):
        modulos[i][8] = (formato >> i) & 1
    modulos[7][8] = (formato >> 6) & 1
    modulos[8][8] = (formato >> 7) & 1
    modulos[8][7] = (formato >> 8) & 1
    for i in range(9, 15):
        modulos[8][14 - i] = (formato >> i) & 1
    for i in range(8):
        modulos[8][tamanho - 1 - i] = (formato >> i) & 1
    for i in range(8, 15):
        modulos[tamanho - 15 + i][8] = (formato >> i) & 1
    modulos[tamanho - 8][8] = 1
    # Informacao de versao
    if versao >= 7:
        resto = versao
        for _ in range(12):
            resto = (resto << 1) ^ ((resto >> 11) * 0x1F25)
        info = (versao << 12) | resto
        for i in range(18):
            bit = (info >> i) & 1
            modulos[i // 3][tamanho - 11 + i % 3] = bit
            modulos[tamanho - 11 + i % 3][i // 3] = bit
    return modulos


def qr_png(texto, escala=10, borda=4):
    modulos = _matriz_qr(texto)
    tamanho = len(modulos)
    lado = (tamanho + 2 * borda) * escala
    linhas = []
    for y in range(lado):
        linha_modulo = y // escala - borda
        linha = bytearray(b"\x00")
        for x in range(lado):
            coluna_modulo = x // escala - borda
            escuro = (0 <= linha_modulo < tamanho
                      and 0 <= coluna_modulo < tamanho
                      and modulos[linha_modulo][coluna_modulo])
            linha.append(0 if escuro else 255)
        linhas.append(bytes(linha))

    def bloco(tipo, dados):
        return (struct.pack(">I", len(dados)) + tipo + dados
                + struct.pack(">I", zlib.crc32(tipo + dados) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", lado, lado, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + bloco(b"IHDR", ihdr)
            + bloco(b"IDAT", zlib.compress(b"".join(linhas), 9))
            + bloco(b"IEND", b""))
