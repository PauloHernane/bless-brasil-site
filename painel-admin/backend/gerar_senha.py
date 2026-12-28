#!/usr/bin/env python3
"""Gera o hash da senha do painel. Rode no seu computador/host:
   python3 gerar_senha.py
Ele pede a senha (nao aparece na tela) e imprime o valor para colocar
na variavel de ambiente PAINEL_SENHA_HASH do backend. Nunca cole a
senha nem o hash em chat/site publico."""
import getpass, sys
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from painel import gerar_hash

senha = getpass.getpass("Senha do painel (min. 12 caracteres): ")
if len(senha) < 12:
    print("Senha curta demais. Use 12+ caracteres."); raise SystemExit(1)
if senha != getpass.getpass("Repita a senha: "):
    print("Senhas diferentes."); raise SystemExit(1)
print("\nPAINEL_SENHA_HASH=" + gerar_hash(senha))
