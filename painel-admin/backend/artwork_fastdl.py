"""FastDL publico do artwork Bless Brasil.

Serve somente os .dff/.txd validados, buscando a copia atual em /models do
servidor Brasilia pela API ja configurada no painel e conferindo SHA-256.
"""
import hashlib
import io
import threading
import urllib.request
import zipfile

BASE_URL = 'https://bless-brasil-painel-admin.onrender.com/artwork/models/'
MODELOS = [{'id': 20001, 'tipo': 'skin', 'dff': 'pf_masc.dff', 'txd': 'pf_masc.txd'}, {'id': 20002, 'tipo': 'skin', 'dff': 'eb_masc.dff', 'txd': 'eb_masc.txd'}, {'id': 20003, 'tipo': 'skin', 'dff': 'hospital_masc.dff', 'txd': 'hospital_masc.txd'}, {'id': 20004, 'tipo': 'skin', 'dff': 'hospital_fem.dff', 'txd': 'hospital_fem.txd'}, {'id': 20005, 'tipo': 'skin', 'dff': 'roxos_masc.dff', 'txd': 'roxos_masc.txd'}, {'id': 20006, 'tipo': 'skin', 'dff': 'roxos_fem.dff', 'txd': 'roxos_fem.txd'}, {'id': 20007, 'tipo': 'skin', 'dff': 'verdes_masc.dff', 'txd': 'verdes_masc.txd'}, {'id': 20008, 'tipo': 'skin', 'dff': 'verdes_fem.dff', 'txd': 'verdes_fem.txd'}, {'id': 20009, 'tipo': 'skin', 'dff': 'mafia_masc.dff', 'txd': 'mafia_masc.txd'}, {'id': 20010, 'tipo': 'skin', 'dff': 'mafia2_masc.dff', 'txd': 'mafia2_masc.txd'}, {'id': 20011, 'tipo': 'skin', 'dff': 'penal_masc.dff', 'txd': 'penal_masc.txd'}, {'id': 20012, 'tipo': 'skin', 'dff': 'smt_masc.dff', 'txd': 'smt_masc.txd'}, {'id': 20013, 'tipo': 'skin', 'dff': 'piloto_masc.dff', 'txd': 'piloto_masc.txd'}, {'id': 20014, 'tipo': 'skin', 'dff': 'aeromoca_fem.dff', 'txd': 'aeromoca_fem.txd'}, {'id': 20015, 'tipo': 'skin', 'dff': 'admin_masc.dff', 'txd': 'admin_masc.txd'}, {'id': 20016, 'tipo': 'skin', 'dff': 'admin_fem.dff', 'txd': 'admin_fem.txd'}, {'id': 20017, 'tipo': 'skin', 'dff': 'civil_masc_azul.dff', 'txd': 'civil_masc_azul.txd'}, {'id': 20018, 'tipo': 'skin', 'dff': 'civil_fem_rosa.dff', 'txd': 'civil_fem_rosa.txd'}, {'id': 20019, 'tipo': 'skin', 'dff': 'staff_masc.dff', 'txd': 'staff_masc.txd'}, {'id': 20020, 'tipo': 'skin', 'dff': 'staff_fem.dff', 'txd': 'staff_fem.txd'}, {'id': 20021, 'tipo': 'skin', 'dff': 'pf_fem.dff', 'txd': 'pf_fem.txd'}, {'id': 20022, 'tipo': 'skin', 'dff': 'pf_lider_masc.dff', 'txd': 'pf_lider_masc.txd'}, {'id': 20023, 'tipo': 'skin', 'dff': 'hospital_fem_jaleco.dff', 'txd': 'hospital_fem_jaleco.txd'}, {'id': 20024, 'tipo': 'skin', 'dff': 'hospital_lider_masc.dff', 'txd': 'hospital_lider_masc.txd'}, {'id': 20050, 'tipo': 'objeto_proposto_nao_registrado', 'dff': 'placa_bless.dff', 'txd': 'placa_bless.txd'}]
ARQUIVOS = {'admin_fem.dff': [90112, 'fedeb3e9eb3b9f69905aca41c81157993261a561d49f1cbd62f4b63628a80cc7', '800bafa6'], 'admin_fem.txd': [133120, '1c09d57d4ca2acf68fbca143670b0946990b0089564e252713de800056ea664f', 'ac3abb20'], 'admin_masc.dff': [88064, '46b2f21f0f2cdefee2d41ea74012d8f21e78da04d554a50bfa8c7009b43637c6', 'a532e47b'], 'admin_masc.txd': [133120, '96cc2a0b1c006a4a4ed545348731a35bc0cbe756b864fdf1ce2def0980a76088', '5c68e89e'], 'aeromoca_fem.dff': [100352, 'c986c7ae51432f97363a3381a3722c28141e689e6311534bcf87f0f6e7cf5151', '4b983a68'], 'aeromoca_fem.txd': [133120, 'b9d48cbb9ef8e29b3f5160f8aad70658af15f710a7e459f5abd226cb07e6d435', 'd71b72c0'], 'civil_fem_rosa.dff': [90112, 'fedeb3e9eb3b9f69905aca41c81157993261a561d49f1cbd62f4b63628a80cc7', '800bafa6'], 'civil_fem_rosa.txd': [133120, '5b66ba8e6263fc7eb6fd5cf178b71b672e93b0afad7d2a72a0d8b2507816ac7b', '270815c4'], 'civil_masc_azul.dff': [88064, '46b2f21f0f2cdefee2d41ea74012d8f21e78da04d554a50bfa8c7009b43637c6', 'a532e47b'], 'civil_masc_azul.txd': [133120, 'a5af3cf6d5ced978d44c2aefa45f6adfa29bbca9e01d8ad0cc9f9856b4b0b677', 'e42feebd'], 'eb_masc.dff': [75776, '64bcb7a831f247b7612f6b59af4486409341ce75ea35f66e662c2097100beffe', '34e24d35'], 'eb_masc.txd': [133120, '4606e7adb57f27dd5ea6f39286f4b9ab58af856cf07b5aa3f82da55dc3a24279', '66764a18'], 'hospital_fem.dff': [100352, 'c986c7ae51432f97363a3381a3722c28141e689e6311534bcf87f0f6e7cf5151', '4b983a68'], 'hospital_fem.txd': [133120, 'e43685e2275450741fc253aeb7f26a93328d1eb51dc834b6a3b13114693dc5b7', '840dba06'], 'hospital_fem_jaleco.dff': [100352, 'c986c7ae51432f97363a3381a3722c28141e689e6311534bcf87f0f6e7cf5151', '4b983a68'], 'hospital_fem_jaleco.txd': [133120, '5e353720880d2bb6c9ce22e48334b6a2780f223d5e9588c9e837d8502108326d', 'efa31787'], 'hospital_lider_masc.dff': [73728, 'b89e912e18fc821ef9d7c1ea38a76c542efee89ce2cdad8ce8cf6d42d42ba0e1', '9486e925'], 'hospital_lider_masc.txd': [133120, 'd4b03e83b8f3458ba71e2b0da4ee629d7c8a96a3b3cc8acce5a70f2dab83586b', 'ae49fba1'], 'hospital_masc.dff': [73728, 'b89e912e18fc821ef9d7c1ea38a76c542efee89ce2cdad8ce8cf6d42d42ba0e1', '9486e925'], 'hospital_masc.txd': [133120, '528c9ee57459fe0167571260798180b089d8d106dd5f92c25d9cee01c0adb96c', '1359f448'], 'mafia2_masc.dff': [75776, '52eba16a54c9841bc3dea6749126556f79a36ed7eacd2450ee96805319f3ba90', 'facd8243'], 'mafia2_masc.txd': [133120, '834521b98442849802a29e7aa8d2ed50220f3fe4ca06cbda52e49c354eb15430', '86833b9b'], 'mafia_masc.dff': [77824, 'fb2ce62ab07c4a132b1bd2de0bf322ed0d239912982cbbfe5b75030960c1273c', 'bcdfaa68'], 'mafia_masc.txd': [133120, '5acad46536717cbad616313e26f1483a928bc383a020d4e64ca6df081d907132', '6ca0abd7'], 'penal_masc.dff': [131072, '780a3f7ae5d044d7a488b164b7df62c9aa9db23022a1a81703d1086dc3969083', '5407edc6'], 'penal_masc.txd': [133120, '173f236f9039494f341b9b884866aaefd1ef788aba1517c4cc29ab7398d16a6f', 'db3abbe4'], 'pf_fem.dff': [90112, 'fedeb3e9eb3b9f69905aca41c81157993261a561d49f1cbd62f4b63628a80cc7', '800bafa6'], 'pf_fem.txd': [133120, '820512313f0cc04509ccf542fdd9a8fd30ded93fa9ad2d43393765d80a774c29', '385e31b5'], 'pf_lider_masc.dff': [77824, 'fb2ce62ab07c4a132b1bd2de0bf322ed0d239912982cbbfe5b75030960c1273c', 'bcdfaa68'], 'pf_lider_masc.txd': [133120, '9df2ccfb646f59fbcd2748c7e38c07608243636f9882c40c2bb83304d5281db3', '31a57d40'], 'pf_masc.dff': [69632, '809c30f9341b5fdb2c2a610d25aee1248a300d01c8cd147100e7ec5c9bce6865', 'a7c8cf95'], 'pf_masc.txd': [133120, 'a1f49f1bb904b15812ab0f88b4dda986cde639f1c19823f95e003348fe95742a', '0aada659'], 'piloto_masc.dff': [69632, '809c30f9341b5fdb2c2a610d25aee1248a300d01c8cd147100e7ec5c9bce6865', 'a7c8cf95'], 'piloto_masc.txd': [133120, 'de52731cfc7b8e804ce5b37eba9f28bcc6ff55b95c777c26f179006d12a51738', 'b4d75b35'], 'placa_bless.dff': [1164, 'd61934f41f688d3d6fcf50c2b961fe307d55d471200a33cf6d331aacca5fd7c7', 'fe21e74c'], 'placa_bless.txd': [133120, '7d1aed7413be8a0b80e7fd756abc18004342bf27284c024588276d9265e7d0d5', '8ec060d6'], 'roxos_fem.dff': [90112, 'fedeb3e9eb3b9f69905aca41c81157993261a561d49f1cbd62f4b63628a80cc7', '800bafa6'], 'roxos_fem.txd': [133120, '3caae8fd1bfa939340dece61372fe527bd6c9c081a6ffddb265df889ac0548a6', '8297ef9b'], 'roxos_masc.dff': [88064, '46b2f21f0f2cdefee2d41ea74012d8f21e78da04d554a50bfa8c7009b43637c6', 'a532e47b'], 'roxos_masc.txd': [133120, 'c8fe444040b8b364308397ce023e9fe4f3e5addf395b67e5f269cf058901c220', '358989f8'], 'smt_masc.dff': [131072, '780a3f7ae5d044d7a488b164b7df62c9aa9db23022a1a81703d1086dc3969083', '5407edc6'], 'smt_masc.txd': [133120, '9819b95d0bbf2c421747042e147db1eb326def3d589a91ffc3a5bac05edc94ed', 'a55dd26b'], 'staff_fem.dff': [90112, 'fedeb3e9eb3b9f69905aca41c81157993261a561d49f1cbd62f4b63628a80cc7', '800bafa6'], 'staff_fem.txd': [133120, 'f574d88d898c935052c22bf6fa8df8775c4f5fcc635105e0601b68dc32a92e3f', 'cc22d7c3'], 'staff_masc.dff': [88064, '46b2f21f0f2cdefee2d41ea74012d8f21e78da04d554a50bfa8c7009b43637c6', 'a532e47b'], 'staff_masc.txd': [133120, '5791069d9538202e8d8c922026478011a1284875e6ce9e9a095e89d6cce0e951', '79ba08fb'], 'verdes_fem.dff': [90112, 'fedeb3e9eb3b9f69905aca41c81157993261a561d49f1cbd62f4b63628a80cc7', '800bafa6'], 'verdes_fem.txd': [133120, 'adfa318f0926c4a03ae2d66617385d94e0c9f7546e483111f9d852e490d6297f', '89b04366'], 'verdes_masc.dff': [88064, '46b2f21f0f2cdefee2d41ea74012d8f21e78da04d554a50bfa8c7009b43637c6', 'a532e47b'], 'verdes_masc.txd': [133120, 'e2c0425ee1727ff3d853dfd98587acb0acb4a46f9d6cba63b910df125e2493e1', '16cde8bd']}
TOTAL_BYTES = 5467276
PACOTE_URL = "https://drive.usercontent.google.com/download?id=1EeNgZswsMayBEcmKyBlf-yJd1_yY8ah5&export=download&confirm=t"
PACOTE_SHA256 = "2b33acbc1439f3b1d531a04e5b25f66173f05bf4a2436e184d1e8907d26471f8"
_cache = {}
_lock = threading.Lock()

def manifest():
    return {
        "versao": 1,
        "servidor": "Bless Brasil Roleplay — Brasília",
        "publicado": True,
        "base_url": BASE_URL,
        "manifest_url": "https://paulohernane.github.io/bless-brasil-site/artwork/manifest.json",
        "manifest_painel_url": "https://bless-brasil-painel-admin.onrender.com/artwork/manifest.json",
        "modelos": MODELOS,
        "arquivos": [
            {"arquivo": nome, "url": BASE_URL + nome, "bytes": dados[0],
              "sha256": dados[1], "crc32": dados[2]}
            for nome, dados in sorted(ARQUIVOS.items())
        ],
        "total_bytes": TOTAL_BYTES,
    }

def _carregar():
    req = urllib.request.Request(PACOTE_URL, headers={"User-Agent": "BlessBrasil FastDL"})
    with urllib.request.urlopen(req, timeout=60) as resposta:
        pacote = resposta.read()
    if hashlib.sha256(pacote).hexdigest() != PACOTE_SHA256:
        raise ValueError("pacote artwork divergente")
    carregados = {}
    with zipfile.ZipFile(io.BytesIO(pacote)) as z:
        for nome, dados in ARQUIVOS.items():
            conteudo = z.read("models/" + nome)
            if len(conteudo) != dados[0] or hashlib.sha256(conteudo).hexdigest() != dados[1]:
                raise ValueError("artwork divergente: " + nome)
            carregados[nome] = conteudo
    return carregados

def obter(nome):
    if nome not in ARQUIVOS:
        return None
    with _lock:
        if not _cache:
            _cache.update(_carregar())
        return _cache[nome]
