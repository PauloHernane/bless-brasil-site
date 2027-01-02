"""Atualizador interno do APK source 2.10 Bless (com.sampmobile.launcher).

GET /apk/update/latest.json (sem login): canal separado do APK
com.bless.cidade (update.json do site). O APK baixa por dentro, confere
SHA-256/tamanho e instala por cima com a mesma assinatura, preservando
a data baixada. Arquivo hospedado no Google Drive do Paulo (leitura).
"""

MANIFEST = {
    "schema": 1,
    "versionCode": 10013,
    "versionName": "2.10-bless3",
    "minVersionCode": 0,
    # Copia nova: o arquivo anterior estourou a quota de download do Drive
    # (devolvia pagina HTML em vez do APK e a instalacao por cima falhava).
    "apkUrl": "https://drive.usercontent.google.com/download?id=1fI1fVTSsS_etNPbkNn2a8h7nkeoDGGnL&export=download&confirm=t",
    "fallbackUrls": [
        "https://drive.usercontent.google.com/download?id=1iMPK87VhUCO8Rl9GzTR54dPMamhhfWBk&export=download&confirm=t",
    ],
    "sha256": "618a70e09e20f6c337e446463df5288879e36fbc27b22a135566979f8c2263b8",
    "sizeBytes": 36749220,
    "changelog": (
        "Bless Brasil bless3: correcao do fechamento ao tocar JOGAR "
        "(banco samp_extra), grafico leve para celular fraco, engrenagem "
        "com Muse/manutencao/logs, identificador de bugs automatico e "
        "tela de dados em portugues. Instala por cima, sem apagar a data."
    ),
    "releasePageUrl": "https://discord.gg/EM4hHKfAe4",
}
