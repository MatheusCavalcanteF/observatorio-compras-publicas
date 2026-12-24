"""Pedidos de retirada de identificação, lidos de um arquivo local que nunca vai para o repositório nem para o site.

O arquivo é um JSON que fica em `dados/`, fora do Git, ou fora do repositório:

    {
      "versao": 1,
      "pedidos": [
        {"protocolo": "2026-001", "data": "2026-12-24", "motivo": "texto livre", "cnpjs": ["CNPJ ou raiz"]},
        {"protocolo": "2026-002", "data": "2026-12-26", "registros": [12345678]}
      ]
    }

- `cnpjs`: CNPJ de 14 posições, com o dígito verificador conferido, ou a raiz de 8. Os dois valem para a empresa
  inteira, com todas as filiais;
- `registros`: número do registro, que está na coluna `registro` do CSV e do Parquet. Vale só para aquela linha;
- `protocolo`, `data` e `motivo`: controle de quem atende. São conferidos na leitura e descartados ali mesmo.

Um pedido atendido tira o nome, o CNPJ, a ressalva e a marca que identifica o fornecedor. O registro continua no
acervo com o preço, a quantidade e o órgão: apagá-lo mudaria as estatísticas e a conciliação com a fonte.

O fornecedor retirado entra na classe "sem confirmação de pessoa jurídica". Uma classe própria diria, na página,
quem fez o pedido; nesta ele se mistura com quem está nela por outro motivo, e a metodologia avisa que ela inclui
nomes que saíram a pedido. Quem já estava sem nome continua na classe em que estava, pela mesma razão.

Cada pedido vale enquanto estiver no arquivo, então nenhum deve ser apagado dele: a coleta seguinte traz o nome de
novo. A versão publicada guarda só um sim ou não de que foi feita com pedidos, e a rodada que parte dela não roda
sem o arquivo (`acervo.py`). Nenhum resumo criptográfico é publicado: as raízes de CNPJ são poucas, e daria para
descobrir qual é testando todas.

As mensagens de erro dizem o número do pedido e o campo, nunca o conteúdo nem o nome do arquivo.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from investigacao.comum import PASTA_DADOS
from investigacao.documento import cnpj_valido, normalizar_documento

VERSAO = 1
CAMPOS_DE_CONTROLE = ("protocolo", "data", "motivo")
CAMPOS = frozenset({"cnpjs", "registros", *CAMPOS_DE_CONTROLE})

_RAIZ = re.compile(r"[0-9A-Z]{8}")


class RetiradasInvalidas(ValueError):
    """O arquivo de retiradas não pode ser usado. A mensagem não traz nada do que está nele."""


@dataclass(frozen=True)
class Retiradas:
    """O que os pedidos tiram, já conferido. O conteúdo não aparece no `repr`, para não ir parar num log."""
    raizes: frozenset[str] = field(default=frozenset(), repr=False)
    registros: frozenset[int] = field(default=frozenset(), repr=False)
    pedidos: int = 0


NENHUMA = Retiradas()


def _recusar(motivo: str):
    raise RetiradasInvalidas(f"O arquivo de retiradas {motivo}") from None  # a causa pode citar o conteúdo


def _conferir_lugar(caminho: Path) -> Path:
    """Dentro do repositório, só em `dados/`, que é fora do Git."""
    caminho = Path(caminho).resolve()
    if caminho.is_relative_to(PASTA_DADOS.parent) and not caminho.is_relative_to(PASTA_DADOS):
        _recusar("precisa ficar em dados/, que não vai para o Git, ou fora do repositório")
    return caminho


def _sem_chave_repetida(pares: list[tuple[str, object]]) -> dict:
    """O JSON aceita a mesma chave duas vezes e fica com a última: um pedido se perderia sem aviso."""
    if len({chave for chave, _ in pares}) != len(pares):
        raise ValueError
    return dict(pares)


def _raiz(valor, onde: str) -> str:
    documento = normalizar_documento(valor) if isinstance(valor, str) else ""
    if not (cnpj_valido(documento) or _RAIZ.fullmatch(documento)):
        _recusar(f"tem um CNPJ inválido ({onde}): use um texto com o CNPJ de 14 posições ou a raiz de 8")
    return documento[:8]


def _registro(valor, onde: str) -> int:
    if not isinstance(valor, int) or isinstance(valor, bool) or valor < 0:
        _recusar(f"tem um registro inválido ({onde}): use o número inteiro da coluna registro")
    return valor


def _lista(pedido: dict, campo: str, onde: str) -> list:
    valores = pedido.get(campo, [])
    if not isinstance(valores, list):
        _recusar(f"tem {campo} que não é uma lista ({onde})")
    return valores


def _conferir_controle(pedido: dict, onde: str) -> None:
    for campo in CAMPOS_DE_CONTROLE:
        if campo in pedido and not isinstance(pedido[campo], str):
            _recusar(f"tem {campo} que não é um texto ({onde})")
    try:
        if "data" in pedido and date.fromisoformat(pedido["data"]).isoformat() != pedido["data"]:
            raise ValueError
    except ValueError:
        _recusar(f"tem data fora do formato AAAA-MM-DD ({onde})")


def carregar(caminho: Path) -> Retiradas:
    """Os pedidos do arquivo. Qualquer coisa fora do formato para tudo: um campo com o nome errado seria um pedido ignorado."""
    caminho = _conferir_lugar(caminho)
    try:
        conteudo = json.loads(caminho.read_text(encoding="utf-8-sig"), object_pairs_hook=_sem_chave_repetida)
    except OSError:
        _recusar("não pôde ser lido")
    except (ValueError, RecursionError):
        _recusar("não é um JSON válido em UTF-8 ou tem uma chave repetida")
    if not isinstance(conteudo, dict) or set(conteudo) != {"versao", "pedidos"} or not isinstance(conteudo["pedidos"], list):
        _recusar("precisa ter só os campos versao e pedidos, e pedidos é uma lista")
    if conteudo["versao"] != VERSAO or isinstance(conteudo["versao"], bool):
        _recusar(f"não é da versão {VERSAO} do formato")
    raizes, registros = set(), set()
    for i, pedido in enumerate(conteudo["pedidos"], 1):
        onde = f"pedido {i}"
        if not isinstance(pedido, dict) or not set(pedido) <= CAMPOS:
            _recusar(f"tem um campo desconhecido ({onde}). Os campos são {', '.join(sorted(CAMPOS))}")
        _conferir_controle(pedido, onde)
        cnpjs, linhas = _lista(pedido, "cnpjs", onde), _lista(pedido, "registros", onde)
        if not cnpjs and not linhas:
            _recusar(f"tem um pedido sem cnpjs nem registros ({onde})")
        raizes |= {_raiz(valor, f"{onde}, item {j} de cnpjs") for j, valor in enumerate(cnpjs, 1)}
        registros |= {_registro(valor, f"{onde}, item {j} de registros") for j, valor in enumerate(linhas, 1)}
    return Retiradas(frozenset(raizes), frozenset(registros), len(conteudo["pedidos"]))
