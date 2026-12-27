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

O histórico privado em dados/historico-retiradas.json guarda só raízes e números de registro. Toda rodada
precisa incluir o conjunto anterior, mesmo sem versão de base. O histórico é atualizado antes de gerar a saída.
Se uma geração falhar, os pedidos continuam valendo. A versão pública guarda só se houve pedidos.

As mensagens de erro dizem o número do pedido e o campo, nunca o conteúdo nem o nome do arquivo.
"""
from __future__ import annotations

import json
import re
from tempfile import NamedTemporaryFile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from investigacao.comum import PASTA_DADOS
from investigacao.documento import cnpj_valido, normalizar_documento

VERSAO = 1
HISTORICO = PASTA_DADOS / "historico-retiradas.json"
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
    pedidos: int = field(default=0, repr=False)

    def __post_init__(self):
        if self.raizes or self.registros:
            object.__setattr__(self, "raizes", frozenset(_raiz(r, "cnpjs") for r in self.raizes))
            object.__setattr__(self, "registros", frozenset(_registro(n, "registros") for n in self.registros))
            if not self.pedidos:
                raise RetiradasInvalidas("Informe os pedidos completos de retirada.")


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


def _historico(obrigatorio: bool) -> tuple[frozenset[str], frozenset[int]]:
    """Ausência só é normal antes da primeira retirada. Um histórico vazio nunca é válido."""
    try:
        dados = json.loads(HISTORICO.read_text(encoding="utf-8"), object_pairs_hook=_sem_chave_repetida)
        if (not isinstance(dados, dict) or set(dados) != {"versao", "raizes", "registros"}
                or type(dados["versao"]) is not int or dados["versao"] != VERSAO
                or not isinstance(dados["raizes"], list) or not isinstance(dados["registros"], list)
                or not (dados["raizes"] or dados["registros"])
                or any(not isinstance(r, str) or not _RAIZ.fullmatch(r) for r in dados["raizes"])
                or any(type(n) is not int or n < 0 for n in dados["registros"])):
            raise ValueError
        return frozenset(dados["raizes"]), frozenset(dados["registros"])
    except FileNotFoundError:
        if not obrigatorio:
            return frozenset(), frozenset()
    except (OSError, ValueError, RecursionError):
        pass
    raise RetiradasInvalidas("Histórico privado ausente ou inválido. Restaure a cópia privada ou refaça o histórico "
                             "com o arquivo completo de --retiradas conforme o README.") from None


def conferir(pedidos: Retiradas, obrigatorio: bool = False) -> None:
    """Só aceita acréscimos. A troca atômica precede qualquer saída, mesmo se o tratamento depois falhar."""
    raizes, registros = _historico(obrigatorio)
    if not (raizes <= pedidos.raizes and registros <= pedidos.registros):
        raise RetiradasInvalidas("Falta pedido já atendido. Use --retiradas com o arquivo completo.")
    if raizes == pedidos.raizes and registros == pedidos.registros:
        return
    dados = {"versao": VERSAO, "raizes": sorted(pedidos.raizes), "registros": sorted(pedidos.registros)}
    try:
        HISTORICO.parent.mkdir(parents=True, exist_ok=True)
        arquivo = NamedTemporaryFile(dir=HISTORICO.parent, mode="w", encoding="utf-8", delete=False)
        temporario = Path(arquivo.name)
        try:
            with arquivo:
                json.dump(dados, arquivo)
            temporario.replace(HISTORICO)
        finally:
            temporario.unlink(missing_ok=True)
    except OSError:
        raise RetiradasInvalidas("Não foi possível guardar o histórico privado de retiradas.") from None
