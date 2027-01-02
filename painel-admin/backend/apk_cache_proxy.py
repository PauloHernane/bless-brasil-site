"""Entrega cache/data da cidade sem cair na quota de download do Drive.

O Drive responde pagina HTML "Quota exceeded" no GET inteiro do cache.zip,
mas aceita Range. O painel busca em blocos e entrega um zip continuo ao APK,
com Content-Length exato. Nenhum arquivo fica gravado no Render.
"""
import urllib.request

ARQUIVOS = {
    "/apk/cache-cidade.zip": (
        ["1258-1omqY6toBH3WNAxE5b2NGHpmP6dy", "1MLVHH4RM8Fx45TG89ccc8KVsDX2JI8dY"], 929761368, "cache.zip"),
    "/apk/data-cidade.zip": (
        ["1TJBwx6L24lS3gJY0B7peZO1u9G__Pgs9", "1N532eLxzkC2HKVCJt5QWgX_xsFnMNg2p"], 193736831, "data-v4.zip"),
}
BLOCO = 1024 * 1024


def _bloco(file_ids, inicio, fim):
    if isinstance(file_ids, (list, tuple)):
        ultimo = None
        for fid in file_ids:
            try:
                return _bloco(fid, inicio, fim)
            except Exception as exc:
                ultimo = exc
        raise ultimo
    url = ("https://drive.usercontent.google.com/download?id=%s"
           "&export=download&confirm=t" % file_id)
    req = urllib.request.Request(url, headers={
        "Range": "bytes=%d-%d" % (inicio, fim),
        "User-Agent": "BlessBrasilPainel/1.0",
    })
    ultimo = None
    for _ in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                dados = resp.read()
            break
        except Exception as exc:
            ultimo = exc
    else:
        raise ultimo
    esperado = fim - inicio + 1
    if len(dados) != esperado:
        raise IOError("bloco curto: %d de %d" % (len(dados), esperado))
    return dados


def servir(handler, rota, somente_cabecalho=False):
    file_id, tamanho, nome = ARQUIVOS[rota]
    # Confere o primeiro bloco antes de prometer o download ao APK.
    primeiro = _bloco(file_id, 0, min(BLOCO, tamanho) - 1)
    if not primeiro.startswith(b"PK"):
        raise IOError("origem nao devolveu zip")
    handler.send_response(200)
    handler.send_header("Content-Type", "application/zip")
    handler.send_header("Content-Disposition",
                        'attachment; filename="%s"' % nome)
    handler.send_header("Content-Length", str(tamanho))
    handler.send_header("Cache-Control", "public, max-age=3600")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    if somente_cabecalho:
        return tamanho
    handler.wfile.write(primeiro)
    pos = len(primeiro)
    while pos < tamanho:
        fim = min(pos + BLOCO, tamanho) - 1
        dados = _bloco(file_id, pos, fim)
        handler.wfile.write(dados)
        pos += len(dados)
    return pos
