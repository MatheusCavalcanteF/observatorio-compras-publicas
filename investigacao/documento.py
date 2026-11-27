"""Normalização e validação do documento do fornecedor: CNPJ numérico ou alfanumérico e CPF.

Desde 31/07/2026 a Receita emite CNPJ com letras: 14 posições, as 12 primeiras de 0 a 9 ou de A a
Z e os 2 dígitos verificadores numéricos. O CNPJ só de dígitos continua valendo, e o MEI continua
numérico por enquanto. Os dígitos verificadores seguem o módulo 11 da Receita, com o valor de cada
caractere igual ao código ASCII menos 48: de 0 a 9 valem 0 a 9, A vale 17 e Z vale 42.

A normalização tira só ponto, barra, hífen e espaço e passa as letras de a a z para maiúsculas.
Qualquer outro caractere fica no texto e torna o documento inválido. Tirar letras, como fazia a
versão anterior, transformaria "ABC11222333000181" num CNPJ numérico que ninguém informou. O CNPJ
zerado fecha a conta do verificador, mas é recusado.
"""
from __future__ import annotations

import re
import string

_SEPARADORES = re.compile(r"[./\- ]")
_FORMATO_CNPJ = re.compile(r"[0-9A-Z]{12}[0-9]{2}")
_FORMATO_CPF = re.compile(r"[0-9]{11}")
# Só de a a z para A a Z. O str.upper() do Python transformaria "ß" em "SS" e "ı" em "I", e um
# caractere de fora viraria letra válida de CNPJ.
_MAIUSCULAS_ASCII = str.maketrans(string.ascii_lowercase, string.ascii_uppercase)
# Base de 12 zeros: os verificadores dão "00" pela conta, mas o número é marcador de documento
# ausente, não CNPJ.
_BASE_ZERADA = "0" * 12


def normalizar_documento(documento) -> str:
    """O documento sem ponto, barra, hífen e espaço, com as letras de a a z em maiúsculas.

    None vira texto vazio. Qualquer outro caractere fica como veio.
    """
    if documento is None:
        return ""
    return _SEPARADORES.sub("", str(documento)).translate(_MAIUSCULAS_ASCII)


def _digito_verificador(parte: str) -> str:
    # Pesos de 2 a 9 da direita para a esquerda, recomeçando em 2 depois do 9.
    soma = sum((ord(caractere) - 48) * (2 + posicao % 8) for posicao, caractere in enumerate(reversed(parte)))
    resto = soma % 11
    return "0" if resto < 2 else str(11 - resto)


def digitos_verificadores_cnpj(base: str) -> str:
    """Os dois dígitos verificadores das 12 primeiras posições de um CNPJ, já normalizadas."""
    if not re.fullmatch(r"[0-9A-Z]{12}", base):
        raise ValueError("A base do CNPJ tem 12 posições de 0 a 9 ou de A a Z")
    primeiro = _digito_verificador(base)
    return primeiro + _digito_verificador(base + primeiro)


def tem_formato_de_cnpj(documento) -> bool:
    """12 posições de 0 a 9 ou de A a Z e 2 dígitos, depois de normalizado, sem conferir o verificador."""
    return bool(_FORMATO_CNPJ.fullmatch(normalizar_documento(documento)))


def cnpj_valido(documento) -> bool:
    """CNPJ numérico ou alfanumérico com formato e dígitos verificadores corretos, depois de
    normalizado. O CNPJ zerado é recusado."""
    normalizado = normalizar_documento(documento)
    return (bool(_FORMATO_CNPJ.fullmatch(normalizado)) and normalizado[:12] != _BASE_ZERADA
            and normalizado[12:] == digitos_verificadores_cnpj(normalizado[:12]))


def tem_formato_de_cpf(documento) -> bool:
    """Onze dígitos de 0 a 9 depois de normalizado. Os dígitos verificadores do CPF não são conferidos."""
    return bool(_FORMATO_CPF.fullmatch(normalizar_documento(documento)))
