"""Tratamento de texto vindo das fontes. Descrição, razão social e marca são dado não confiável."""
from __future__ import annotations

import csv
import html
import io
import re
import unicodedata

_INICIO_DE_FORMULA = ("=", "+", "-", "@", "\t", "\r")
_CONTROLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def escapar_html(valor) -> str:
    """Texto pronto para entrar em HTML, inclusive dentro de atributo entre aspas."""
    return html.escape(_CONTROLE.sub("", "" if valor is None else str(valor)), quote=True)


def neutralizar_celula(valor) -> str:
    """Impede que uma planilha interprete a célula como fórmula.

    Célula que começa com =, +, -, @, tabulação ou retorno de carro ganha um apóstrofo na
    frente. Números negativos legítimos devem ser gravados como número, não passar por aqui.
    """
    texto = "" if valor is None else str(valor)
    if texto.lstrip(" ").startswith(_INICIO_DE_FORMULA) or texto.startswith(_INICIO_DE_FORMULA):
        return "'" + texto
    return texto


def gerar_csv(cabecalho: list[str], linhas: list[list]) -> str:
    """CSV com separador ponto e vírgula. Textos são neutralizados; números ficam como estão."""
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=";", lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    escritor.writerow([neutralizar_celula(celula) for celula in cabecalho])
    for linha in linhas:
        escritor.writerow([celula if isinstance(celula, (int, float)) and not isinstance(celula, bool)
                           else neutralizar_celula(celula) for celula in linha])
    return saida.getvalue()


def url_segura(valor: str, dominios: tuple[str, ...]) -> str | None:
    """Aceita só links HTTPS para os domínios informados; qualquer outra coisa vira None."""
    # fullmatch, e não match com $: o $ aceita uma quebra de linha no fim do texto.
    correspondencia = re.fullmatch(r"https://([A-Za-z0-9.-]+)(/[^\s\"'<>]*)?", str(valor or ""))
    if correspondencia and correspondencia.group(1).lower() in dominios:
        return valor
    return None


def sem_acentos(valor: str) -> str:
    decomposto = unicodedata.normalize("NFKD", valor)
    return "".join(letra for letra in decomposto if not unicodedata.combining(letra))


def normalizar_unidade(valor) -> str:
    """Forma comparável de uma unidade de fornecimento: sem acento, caixa alta, espaços simples.

    "Unidade", "UNIDADE" e "Unidade  " viram "UNIDADE". Não junta sinônimos ("UN" e
    "UNIDADE" continuam diferentes): isso depende de uma tabela de equivalência revisada.
    """
    texto = sem_acentos("" if valor is None else str(valor)).upper()
    texto = re.sub(r"[\s ]+", " ", texto).strip(" .")
    return texto
