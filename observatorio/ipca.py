"""Série oficial do IPCA e correção dos preços pela inflação.

A série é o número-índice mensal do IBGE (agregado 1737, variável 2266, dezembro de 1993 = 100), da API de agregados, que é
gratuita e não pede chave (medição 18). Um pedido traz a série inteira.

    python -m observatorio.ipca baixar --saida dados/ipca.json

O arquivo guarda a fonte, o endereço, a hora da coleta, o SHA-256 da resposta como ela chegou e o índice de cada mês. Dentro
do repositório ele só fica em `dados/`, fora do Git. Ele é conferido ao baixar e de novo a cada leitura: meses em ordem, sem
buraco nem repetição, índice acima de zero, dezembro de 1993 igual a 100 e nenhum salto fora de SALTOS, que contém com folga
todos os da série e pega um número truncado.

Correção. Para uma compra do mês M e um mês de referência R:

    preço corrigido = preço x (índice de R / índice de M)

R é o último mês da série, a não ser que se peça outro. Compra de mês posterior a R ou sem data não tem preço corrigido: o
IBGE divulga o índice de um mês no começo do seguinte, e nenhuma inflação é estimada enquanto isso. Quem usa a correção conta
quantos ficaram de fora e por quê.

O preço da compra nunca é trocado. O corrigido é calculado na hora, a cada geração, a partir do preço e da data. Por isso os
Parquet, a conciliação e os anexos de uma versão não têm nada de IPCA, e uma versão anterior serve de base com qualquer mês de
referência.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import zlib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

VERSAO = 1
DOMINIO = "servicodados.ibge.gov.br"
FONTE = "IBGE, Sistema Nacional de Índices de Preços ao Consumidor, API de agregados"
AGREGADO, VARIAVEL = 1737, 2266
BASE = "dezembro de 1993 = 100"
ENDERECO = f"https://{DOMINIO}/api/v3/agregados/{AGREGADO}/periodos/all/variaveis/{VARIAVEL}?localidades=N1[all]"
MES_DA_BASE = "1993-12"
SALTOS = (0.95, 2.0)  # razão entre meses seguidos; na série inteira vai de 0,993 a 1,824
TAMANHO_MAXIMO = 5_000_000  # bytes, já descomprimida; a resposta tem 17 kB

SEM_DATA, DEPOIS, ANTES = "sem_data", "depois_do_ultimo_ipca", "antes_da_serie"

_MES = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
_PERIODO = re.compile(r"[0-9]{4}(?:0[1-9]|1[0-2])")
_VALOR = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_HORA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_GZIP = bytes((0x1F, 0x8B))
_CAMPOS = frozenset({"versao", "fonte", "endereco", "agregado", "variavel", "base", "coletado_em", "sha256", "indices"})


class IpcaInvalido(ValueError):
    """A série não segue o contrato, veio de outra fonte ou o arquivo não pode ser usado."""


def _recusar(motivo: str):
    raise IpcaInvalido(f"Série do IPCA recusada: {motivo}") from None


# ---------- contrato ----------

def _mes_seguinte(mes: str) -> str:
    ano, numero = int(mes[:4]), int(mes[5:])
    return f"{ano + numero // 12:04d}-{numero % 12 + 1:02d}"


def validar(indices: dict[str, float]) -> dict[str, float]:
    """A série, se ela segue o contrato. As mensagens dizem o mês em que ele quebrou."""
    if not isinstance(indices, dict) or not indices:
        _recusar("não tem nenhum mês")
    anterior = None
    for mes, valor in indices.items():
        if not isinstance(mes, str) or not _MES.fullmatch(mes):
            _recusar("há um mês fora do formato AAAA-MM")
        if not isinstance(valor, (int, float)) or isinstance(valor, bool) or not math.isfinite(valor) or valor <= 0:
            _recusar(f"o índice de {mes} não é um número maior que zero")
        if anterior is not None:
            if mes <= anterior:
                _recusar(f"{mes} vem depois de {anterior}: os meses estão fora de ordem")
            if mes != _mes_seguinte(anterior):
                _recusar(f"falta o mês {_mes_seguinte(anterior)}")
            if not SALTOS[0] <= valor / indices[anterior] <= SALTOS[1]:
                _recusar(f"o índice de {mes} não é plausível ao lado do de {anterior}")
        anterior = mes
    if indices.get(MES_DA_BASE, 100) != 100:
        _recusar(f"o índice de {MES_DA_BASE} não é 100, e a base deixou de ser {BASE}")
    return indices


def _exigir_a_base(indices: dict[str, float]) -> None:
    """Uma série cortada no começo passaria pelo resto do contrato, sem dar para conferir a base."""
    if MES_DA_BASE not in indices:
        _recusar(f"falta {MES_DA_BASE}, o mês da base")


def _sem_chave_repetida(pares: list[tuple[str, object]]) -> dict:
    if len({chave for chave, _ in pares}) != len(pares):
        raise ValueError
    return dict(pares)


def _descomprimir(corpo: bytes) -> bytes:
    """A API às vezes responde em gzip sem que o pedido aceite isso."""
    if not corpo.startswith(_GZIP):
        return corpo
    leitor = zlib.decompressobj(wbits=zlib.MAX_WBITS | 16)
    aberto = leitor.decompress(corpo, TAMANHO_MAXIMO + 1)
    if not leitor.eof and len(aberto) <= TAMANHO_MAXIMO:
        raise ValueError
    return aberto


def ler_resposta(corpo: bytes) -> dict[str, float]:
    """O índice de cada mês, tirado da resposta da API. Qualquer coisa fora do formato conhecido para a leitura."""
    try:
        aberto = _descomprimir(corpo)
        if len(aberto) > TAMANHO_MAXIMO:
            raise ValueError
        (variavel,) = json.loads(aberto, object_pairs_hook=_sem_chave_repetida)
        (resultado,) = variavel["resultados"]
        (do_brasil,) = resultado["series"]
        certo = variavel["id"] == str(VARIAVEL) and BASE in variavel["variavel"] and resultado["classificacoes"] == [] \
            and do_brasil["localidade"]["id"] == "1" and do_brasil["localidade"]["nivel"]["id"] == "N1"
        serie = do_brasil["serie"]
        if not certo or not isinstance(serie, dict):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError, zlib.error, RecursionError):
        _recusar("a resposta não tem o formato conhecido, com o número-índice do Brasil")
    if not serie:
        _recusar("não tem nenhum mês")
    indices = {}
    for periodo, valor in serie.items():
        if not _PERIODO.fullmatch(periodo):
            _recusar("há um período que não é um mês")
        mes = f"{periodo[:4]}-{periodo[4:]}"
        if not isinstance(valor, str) or not _VALOR.fullmatch(valor):  # a fonte escreve "..." onde não há valor
            _recusar(f"o índice de {mes} não é um número maior que zero")
        indices[mes] = float(valor)
    validar(indices)
    _exigir_a_base(indices)
    return indices


# ---------- correção ----------

@dataclass(frozen=True)
class Serie:
    """A série conferida e o mês para o qual os preços são corrigidos."""
    indices: dict[str, float]
    referencia: str
    procedencia: dict = field(default_factory=dict)

    def motivo(self, data: str | None) -> str | None:
        """Por que uma compra dessa data não tem correção; None se tem."""
        if not data:
            return SEM_DATA
        if data[:7] > self.referencia:
            return DEPOIS
        return None if data[:7] in self.indices else ANTES

    def corrigir(self, preco: float | None, data: str | None) -> float | None:
        """O preço em valores do mês de referência, ou None se não há preço ou não há como corrigir."""
        if preco is None or self.motivo(data) is not None:
            return None
        return preco * (self.indices[self.referencia] / self.indices[data[:7]])

    def contar(self, datas: Iterable[str | None]) -> dict:
        """Quantos têm correção e quantos ficaram sem, por motivo."""
        motivos = Counter(self.motivo(data) for data in datas)
        return {"corrigidos": motivos[None], "sem_correcao": {motivo: motivos[motivo] for motivo in (DEPOIS, SEM_DATA, ANTES)}}

    def publicavel(self) -> dict:
        """O que vai para o site: a série como foi baixada e o mês de referência usado."""
        return {**self.procedencia, "referencia": self.referencia, "indices": self.indices}


def montar(indices: dict[str, float], referencia: str | None = None, procedencia: dict | None = None) -> Serie:
    """A série conferida. Sem `referencia`, vale o último mês."""
    validar(indices)
    referencia = referencia or max(indices)
    if referencia not in indices:
        _recusar("o mês de referência não está nela")
    return Serie(dict(indices), referencia, procedencia or {})


def carregar(caminho: Path, referencia: str | None = None) -> Serie:
    """A série de um arquivo gravado por `baixar`, conferida inteira de novo."""
    try:
        conteudo = json.loads(Path(caminho).read_text(encoding="utf-8"), object_pairs_hook=_sem_chave_repetida)
    except OSError:
        _recusar("o arquivo não pôde ser lido; baixe com 'python -m observatorio.ipca baixar'")
    except (ValueError, RecursionError):
        _recusar("o arquivo não é um JSON válido")
    try:
        certo = (set(conteudo) == _CAMPOS and type(conteudo["versao"]) is int and conteudo["versao"] == VERSAO
                 and conteudo["fonte"] == FONTE and conteudo["endereco"] == ENDERECO
                 and (conteudo["agregado"], conteudo["variavel"], conteudo["base"]) == (AGREGADO, VARIAVEL, BASE)
                 and _HORA.fullmatch(conteudo["coletado_em"]) and _SHA256.fullmatch(conteudo["sha256"]))
    except TypeError:
        certo = False
    if not certo:
        _recusar("o arquivo não tem a procedência esperada")
    serie = montar(conteudo["indices"], referencia, {campo: valor for campo, valor in conteudo.items() if campo != "indices"})
    _exigir_a_base(serie.indices)
    return serie


# ---------- coleta ----------

def _conferir_saida(saida: Path) -> Path:
    """Dentro do repositório, só em `dados/`, que é fora do Git."""
    from observatorio import coletar  # aqui dentro porque coletar.py importa exportar.py, que importa este módulo
    saida = Path(saida).resolve()
    dados = coletar.RAIZ / "dados"
    if saida.suffix != ".json" or (saida.is_relative_to(coletar.RAIZ) and not saida.is_relative_to(dados)):
        raise coletar.PedidoInvalido("A série do IPCA vai para um arquivo .json em dados/ ou fora do repositório")
    return saida


def baixar(saida: Path, coletor=None, depois_de_bloqueio: bool = False, teto: int | None = None) -> dict:
    """Baixa, confere e grava a série. Se algo falha, o arquivo que já existia continua como estava. Devolve um resumo."""
    from observatorio import coletar  # aqui dentro pelo mesmo motivo
    saida = _conferir_saida(saida)
    coletor = coletor or coletar.cliente_da_execucao(saida.with_suffix(""), DOMINIO, teto, depois_de_bloqueio=depois_de_bloqueio)
    resposta = coletor.obter(ENDERECO, usar_cache=False)
    if resposta.status != 200:
        raise coletar.RespostaInesperada("IPCA: " + (f"a fonte respondeu {resposta.status}" if resposta.status else "a conexão falhou"))
    indices = ler_resposta(resposta.corpo)
    saida.parent.mkdir(parents=True, exist_ok=True)
    coletar._gravar_inteiro(saida, {
        "versao": VERSAO, "fonte": FONTE, "endereco": ENDERECO, "agregado": AGREGADO, "variavel": VARIAVEL, "base": BASE,
        "coletado_em": resposta.coletado_em, "sha256": hashlib.sha256(resposta.corpo).hexdigest(), "indices": indices})
    return {"meses": len(indices), "primeiro_mes": min(indices), "ultimo_mes": max(indices), "coletado_em": resposta.coletado_em}


def main(argumentos: list[str] | None = None) -> int:
    from investigacao import coleta
    from observatorio import coletar
    leitor = argparse.ArgumentParser(prog="python -m observatorio.ipca", description=__doc__.splitlines()[0])
    comandos = leitor.add_subparsers(dest="comando", required=True)
    b = comandos.add_parser("baixar", help="baixa a série mensal do IBGE (usa a rede, um pedido)")
    b.add_argument("--saida", type=Path, required=True, help="arquivo .json, em dados/ ou fora do repositório")
    b.add_argument("--teto", type=int, help="máximo de requisições nesta execução (padrão: o do catálogo de fontes)")
    b.add_argument("--depois-de-bloqueio", action="store_true", help="volta a pedir depois de a fonte ter bloqueado")
    opcoes = leitor.parse_args(argumentos)
    try:
        resumo = baixar(opcoes.saida, depois_de_bloqueio=opcoes.depois_de_bloqueio, teto=opcoes.teto)
    except (coletar.RespostaInesperada, coleta.TetoAtingido) as erro:
        print(f"{erro}. Rode o mesmo comando para tentar de novo.", file=sys.stderr)
        return coletar.SAIDA_RETOMAVEL
    except (IpcaInvalido, coletar.PedidoInvalido, coleta.ErroDeColeta) as erro:
        print(f"{'Fonte bloqueada: ' if isinstance(erro, coleta.FonteBloqueada) else ''}{erro}", file=sys.stderr)
        return coletar.SAIDA_ERRO
    print(json.dumps(resumo, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    # O módulo de verdade, e não esta cópia: as exceções precisam ser as mesmas dos outros módulos.
    from observatorio.ipca import main as principal
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(principal())
