"""Mascaramento de fornecedor pessoa física e microempreendedor individual (MEI).

Regra do projeto: pessoa física não aparece com nome nem CPF. Ela é agregada como
"pessoa física (n)". MEI recebe o mesmo cuidado, porque a razão social costuma ser o
nome da pessoa, às vezes acompanhado do CPF.

As fontes de compras não trazem um campo "é MEI". Enquanto o cadastro do CNPJ não é
cruzado, a identificação é feita por indícios, e na dúvida o fornecedor é mascarado:

- documento com 11 dígitos, documento mascarado ou tipo de pessoa "PF": pessoa física;
- razão social que começa com os 8 primeiros dígitos de um CNPJ, forma usada no
  registro de empresário individual ("12.345.678 NOME SOBRENOME"), ou que termina com
  11 dígitos (o CPF do titular): tratado como MEI;
- natureza jurídica "Empresário (Individual)" (código 213-5): tratado como MEI;
- sem documento e sem razão social: não identificado.

Um empresário individual que não seja MEI também é mascarado por essa regra. É o lado
seguro do erro. O contrário pode acontecer: um MEI cuja razão social não siga esses
padrões e cuja natureza jurídica não venha na fonte passa como pessoa jurídica.
"""
from __future__ import annotations

import re

PESSOA_FISICA = "pessoa física"
MEI = "microempreendedor individual"
NAO_IDENTIFICADO = "não identificado"
PESSOA_JURIDICA = "pessoa jurídica"

_COMECA_COM_RAIZ_CNPJ = re.compile(r"^\s*\d{2}\.?\d{3}\.?\d{3}\s+\D")
_TERMINA_COM_CPF = re.compile(r"(^|\D)\d{3}\.?\d{3}\.?\d{3}-?\d{2}\s*$")
_NATUREZA_INDIVIDUAL = {"2135", "213-5"}


def so_digitos(valor) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def classificar_fornecedor(documento=None, nome=None, tipo_pessoa=None, natureza_juridica=None) -> str:
    """Devolve PESSOA_FISICA, MEI, NAO_IDENTIFICADO ou PESSOA_JURIDICA."""
    documento_texto = str(documento or "").strip()
    digitos = so_digitos(documento_texto)
    nome = str(nome or "").strip()
    tipo = str(tipo_pessoa or "").strip().upper()
    if tipo == "PF" or "*" in documento_texto or len(digitos) == 11:
        return PESSOA_FISICA
    if not digitos and not nome:
        return NAO_IDENTIFICADO
    if len(digitos) != 14:
        # Documento ausente ou em formato que não é CNPJ: não dá para afirmar que é empresa.
        return PESSOA_FISICA
    if str(natureza_juridica or "").strip() in _NATUREZA_INDIVIDUAL:
        return MEI
    if _COMECA_COM_RAIZ_CNPJ.search(nome) or _TERMINA_COM_CPF.search(nome):
        return MEI
    return PESSOA_JURIDICA


def fornecedor_publico(documento=None, nome=None, tipo_pessoa=None, natureza_juridica=None) -> dict:
    """O que pode ser exibido sobre um fornecedor. Pessoa física e MEI saem sem nome e sem documento."""
    classe = classificar_fornecedor(documento, nome, tipo_pessoa, natureza_juridica)
    if classe == PESSOA_JURIDICA:
        return {"classe": classe, "documento": so_digitos(documento), "nome": str(nome or "").strip()}
    return {"classe": classe, "documento": None, "nome": None}


def agregar_fornecedores(fornecedores: list[dict]) -> list[dict]:
    """Conta compras por fornecedor exibível. Pessoas físicas e MEI viram uma linha só cada, "rótulo (n)".

    O n é o número de registros, não de pessoas: contar pessoas exigiria guardar o identificador.
    """
    juridicas: dict[str, dict] = {}
    mascarados: dict[str, int] = {}
    for fornecedor in fornecedores:
        if fornecedor["classe"] == PESSOA_JURIDICA:
            linha = juridicas.setdefault(fornecedor["documento"], {"classe": PESSOA_JURIDICA,
                                                                   "documento": fornecedor["documento"],
                                                                   "nome": fornecedor["nome"], "registros": 0})
            linha["registros"] += 1
        else:
            mascarados[fornecedor["classe"]] = mascarados.get(fornecedor["classe"], 0) + 1
    linhas = sorted(juridicas.values(), key=lambda linha: (-linha["registros"], linha["documento"]))
    for classe in (PESSOA_FISICA, MEI, NAO_IDENTIFICADO):
        if classe in mascarados:
            linhas.append({"classe": classe, "documento": None,
                           "nome": f"{classe} ({mascarados[classe]})", "registros": mascarados[classe]})
    return linhas
