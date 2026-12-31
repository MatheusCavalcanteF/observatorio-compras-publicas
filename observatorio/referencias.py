"""Preços de referência oficiais: combustíveis, da ANP, e medicamentos, da CMED. Só biblioteca padrão.

Lê os arquivos que as duas fontes publicam e compara um preço de compra com eles. A referência da ANP entra nas páginas de combustível
quando a geração recebe `--anp`. A da CMED fica fora do site: o Compras.gov.br não informa qual apresentação foi comprada. A medição 20 mostra
de onde vêm os arquivos e o que dá para comparar.

ANP: levantamento de preços de combustíveis
-------------------------------------------
Um CSV, solto ou dentro de um zip, com um preço por posto, produto e dia de coleta. É preço de bomba: o que o consumidor paga no varejo.
`agregar_anp` resume por mês, UF e produto. O arquivo traz nome, CNPJ e endereço do posto; daqui só sai um número de ordem, usado
para contar postos.

`coletas` e `postos` são contas diferentes: o mesmo posto é visitado mais de uma vez no mês. Um resumo com menos de MINIMO_DE_POSTOS não
vira referência.

`baixar-anp` acha os arquivos pela página da ANP, porque o nome dos mensais não segue regra, e traz os últimos semestres e os meses que vieram
depois deles. O que já está na pasta e bate com o manifesto não é pedido de novo. O resultado é um JSON só com os resumos, por mês, UF e produto,
que é o que a geração lê e o site publica. `resumir-anp` refaz esse JSON com os arquivos da pasta, sem rede. A pasta
guarda os mensais mesmo depois que sai o semestre deles; sem `--so`, vale o semestre. A pasta e o JSON ficam em `dados/` ou fora de qualquer
repositório.

CMED: preços máximos de medicamentos
------------------------------------
Um XLSX com uma linha por apresentação e duas famílias de colunas, uma por alíquota de ICMS: Preço Fábrica (PF) e Preço Máximo de Venda ao
Governo (PMVG). A coluna PMVG vem preenchida em todas as linhas, mas só vale para o medicamento com "Sim" em CAP. Nos outros, diz
o cabeçalho da própria lista, o limite nas vendas ao governo é o PF. `limite_para_o_governo` aplica essa regra. Medicamento de regime
"Liberado" não tem limite.

A alíquota é a do estado de destino, e a lista não diz qual é a de cada um: quem compara tem de informar.

O preço é o da embalagem inteira. `unidades_na_embalagem` só responde quando a apresentação não deixa dúvida: comprimido, cápsula ou drágea,
sem outro número no meio e sem kit.

A lista identifica a apresentação por código GGREM, registro e EAN, que o Compras.gov.br não informa. Princípio ativo igual não basta: a
concentração, a forma e a quantidade mudam o preço. Por isso não há busca por nome.

Comparação
----------
`comparar_com_referencia` devolve a razão entre o preço da compra e a referência, só com a mesma unidade física, uma data dentro da
vigência e a mesma UF ou alíquota. Fora disso não há razão, e o motivo sai escrito. A ressalva vai sempre junto. A função não classifica o
preço nem a compra. `comparar_grupo` faz isso com as compras de um código e uma unidade, sempre com o preço da época dos dois lados.

Rodar: python -m observatorio.referencias baixar-anp --pasta dados/referencias --saida dados/anp.json [--semestres 4]
       python -m observatorio.referencias resumir-anp --pasta dados/referencias --saida dados/anp.json [--so arquivo ...]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import math
import re
import sys
import time
import zipfile
import zlib
from array import array
from calendar import monthrange
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import NamedTuple
from xml.etree import ElementTree

from investigacao import coleta, estatistica
from investigacao.coleta import Coletor
from investigacao.comum import em_pasta_versionada
from investigacao.texto import sem_acentos
from observatorio import licitacon

LIMITE_ABERTO = 1_000_000_000  # bytes de um arquivo já descompactado: o maior das duas fontes tem 73 milhões
MINIMO_DE_POSTOS = 5  # com menos, mediana e quartis são quase o preço de um posto

LITRO, METRO_CUBICO, BOTIJAO = "litro", "m³", "botijão de 13 kg"
COMPRIMIDO, CAPSULA, DRAGEA, EMBALAGEM = "comprimido", "cápsula", "drágea", "embalagem"


class ReferenciaInvalida(ValueError):
    """O arquivo não segue o contrato. A mensagem diz a linha e o campo, nunca o conteúdo: o da ANP traz nome e endereço de posto."""


class FonteNaoEntregou(coleta.ErroDeColeta):
    """A fonte respondeu outra coisa ou o arquivo chegou pela metade. Vale tentar de novo."""


def _recusar(motivo: str):
    raise ReferenciaInvalida(motivo) from None


_NUMERO = re.compile(r"(?:[0-9]{1,3}(?:\.[0-9]{3})+|[0-9]+)(?:,[0-9]+)?")
_INTEIRO = re.compile(r"[0-9]{1,18}")  # tem teto porque int() recusa texto com milhares de algarismos


def _preco(texto: str, onde: str) -> float:
    """Número com vírgula decimal, maior que zero. "6", "6,5" e "1.234,56" valem; "6.49" não, porque o ponto é de milhar."""
    texto = texto.strip()
    valor = float(texto.replace(".", "").replace(",", ".")) if _NUMERO.fullmatch(texto) else 0.0
    if not 0 < valor < math.inf:
        _recusar(f"{onde}: o preço não é um número maior que zero")
    return valor


def _arredondar(valor: float) -> float:
    """Quatro casas. Até 0,00005 elas zerariam ou dobrariam o valor, que fica com sete algarismos."""
    return round(valor, 4) if valor > 0.00005 else float(f"{valor:.6e}")


def _preco_valido(preco) -> bool:
    return isinstance(preco, (int, float)) and not isinstance(preco, bool) and 0 < preco < math.inf


# ---------- download ----------

def conferir_destino(caminho: Path) -> Path:
    """Arquivo da fonte não vai para o Git, e não se grava por cima do que já foi baixado."""
    caminho = Path(caminho).resolve()
    if em_pasta_versionada(caminho):
        raise ValueError("O arquivo da fonte precisa ficar em dados/ ou fora de qualquer repositório")
    if caminho.exists():
        raise ValueError("Já existe um arquivo com esse nome")
    return caminho


def baixar(coletor: Coletor, url: str, destino: Path) -> dict:
    """Baixa em fluxo e devolve a procedência. O nome final só aparece com o arquivo inteiro."""
    destino = conferir_destino(destino)
    with coletor.fluxo(url) as resposta:
        if resposta.status != 200:
            raise FonteNaoEntregou(f"A fonte respondeu {resposta.status}")
        destino.parent.mkdir(parents=True, exist_ok=True)
        parcial, resumo = destino.with_name(destino.name + ".parcial"), hashlib.sha256()
        try:
            with parcial.open("wb") as saida:
                for bloco in resposta.blocos:
                    saida.write(bloco)
                    resumo.update(bloco)
            esperado = resposta.cabecalho("content-length")
            confere = esperado is None or (_INTEIRO.fullmatch(esperado.strip()) is not None and int(esperado) == resposta.bytes_lidos)
            if not resposta.bytes_lidos or not confere:
                raise FonteNaoEntregou("O arquivo chegou vazio ou incompleto")
            parcial.replace(destino)
        finally:
            parcial.unlink(missing_ok=True)
        return {"url": url, "bytes": resposta.bytes_lidos, "sha256": resumo.hexdigest(), "coletado_em": resposta.coletado_em,
                "tipo": resposta.cabecalho("content-type")}


MANIFESTO = "manifesto.json"


def ler_manifesto(pasta: Path) -> dict[str, dict]:
    """O que já foi baixado para a pasta: endereço, tamanho, SHA-256 e hora de cada arquivo. Sem manifesto, nada foi."""
    caminho = Path(pasta) / MANIFESTO
    if not caminho.is_file():
        return {}
    try:
        manifesto = json.loads(caminho.read_text(encoding="utf-8"), object_pairs_hook=_sem_chave_repetida)
    except OSError:
        _recusar(f"O {MANIFESTO} da pasta não pôde ser lido")
    except (ValueError, RecursionError):
        _recusar(f"O {MANIFESTO} da pasta não é um JSON válido ou tem uma chave repetida")
    if not isinstance(manifesto, dict) or not all(isinstance(nome, str) and isinstance(dados, dict) for nome, dados in manifesto.items()):
        _recusar(f"O {MANIFESTO} da pasta não tem o formato esperado")
    return manifesto


def integro(pasta: Path, nome: str, manifesto: dict[str, dict]) -> bool:
    caminho, dados = Path(pasta) / nome, manifesto.get(nome)
    if not isinstance(dados, dict) or not isinstance(dados.get("sha256"), str) or not caminho.is_file():
        return False
    with caminho.open("rb") as arquivo:
        return hashlib.file_digest(arquivo, "sha256").hexdigest() == dados["sha256"]


def trazer(pasta: Path, nome: str, endereco: str, coletor: Coletor, manifesto: dict[str, dict]) -> None:
    """Baixa o arquivo que ainda não está na pasta e atualiza o manifesto. O que está e bate com ele não é pedido de novo.

    Se o manifesto não puder ser gravado, o arquivo sai da pasta e `manifesto` fica como estava: a execução seguinte o baixa de novo.
    """
    pasta = Path(pasta)
    if integro(pasta, nome, manifesto):
        return
    if (pasta / nome).exists():
        _recusar(f"{nome} não bate com o manifesto: mova o arquivo ou use outra pasta")
    inicio = time.perf_counter()
    entrada = {**baixar(coletor, endereco, pasta / nome), "segundos": round(time.perf_counter() - inicio, 2)}
    provisorio = (pasta / MANIFESTO).with_suffix(".tmp")
    try:
        novo = {**manifesto, nome: entrada}
        provisorio.write_text(json.dumps(novo, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        provisorio.replace(pasta / MANIFESTO)
    except BaseException:  # também a interrupção pelo teclado
        (pasta / nome).unlink(missing_ok=True)
        raise
    finally:
        provisorio.unlink(missing_ok=True)
    manifesto[nome] = entrada


# ---------- ANP: a página e os arquivos dela ----------

DOMINIO = "www.gov.br"
GOV = f"https://{DOMINIO}"
PAGINA_DA_ANP = GOV + "/anp/pt-br/centrais-de-conteudo/dados-abertos/serie-historica-de-precos-de-combustiveis"
SEMESTRES = 4  # com a página, os dois grupos e até seis meses depois do último semestre, dá 27 pedidos; o teto da fonte é 30
MESES = "Janeiro Fevereiro Março Abril Maio Junho Julho Agosto Setembro Outubro Novembro Dezembro".split()
GRUPOS = ("gasolina-etanol", "diesel-gnv", "glp")
_DO_SEMESTRE = {"gasolina-etanol": "ca", "diesel-gnv": "ca", "glp": "glp"}  # "ca" é o arquivo semestral de combustíveis automotivos
_ARQUIVOS_DA_ANP = GOV + "/anp/pt-br/centrais-de-conteudo/dados-abertos/arquivos/shpc/"


def ligacoes(pagina: str) -> list[tuple[str, str]]:
    """Pares (endereço completo, texto) das ligações da página, sem repetir endereço."""
    vistas = {}
    for endereco, texto in re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', pagina, re.S):
        endereco = html.unescape(endereco)
        completo = GOV + endereco if endereco.startswith("/") else endereco
        vistas.setdefault(completo, " ".join(html.unescape(re.sub(r"<[^>]+>", " ", texto)).split()))
    return list(vistas.items())


def nome_do_arquivo(endereco: str) -> str:
    return endereco.split("/@@")[0].rsplit("/", 1)[-1]


def mensais_da_anp(pagina: str) -> dict[tuple[str, str], str]:
    """Endereço por (mês, grupo de produtos). O mês sai do texto da ligação, porque o nome do arquivo não segue regra."""
    saida = {}
    for endereco, texto in ligacoes(pagina):
        achado = re.fullmatch(r"(\w+) de ([0-9]{4})", texto)
        grupo = next((grupo for grupo in GRUPOS if grupo in endereco), None)
        if endereco.startswith(f"{_ARQUIVOS_DA_ANP}dsan/") and achado and achado[1] in MESES and grupo:
            saida[(f"{achado[2]}-{MESES.index(achado[1]) + 1:02d}", grupo)] = endereco
    return saida


def semestrais_da_anp(pagina: str, grupo: str) -> dict[str, str]:
    """Endereço por semestre, como "2026-1", do mais novo para o mais antigo. `grupo` é "ca" (automotivos) ou "glp"."""
    achados = ((re.fullmatch(r"([12])[º°] semestre de ([0-9]{4})", texto), endereco) for endereco, texto in ligacoes(pagina))
    lista = {f"{achado[2]}-{achado[1]}": endereco for achado, endereco in achados
             if achado and endereco.startswith(f"{_ARQUIVOS_DA_ANP}dsas/{grupo}/")}
    return dict(sorted(lista.items(), reverse=True))


def _ultimo_mes(semestre: str) -> str:
    """O mês em que o semestre termina: "2026-1" vai até "2026-06"."""
    return f"{semestre[:4]}-{6 * int(semestre[5:]):02d}"


def escolher_da_anp(pagina: str, semestres: int = SEMESTRES) -> dict[str, str]:
    """Nome local e endereço dos últimos `semestres` de cada grupo e dos meses que vieram depois deles, sem mês repetido."""
    mensais, escolhidos = mensais_da_anp(pagina), {}
    for grupo in GRUPOS:
        por_semestre = semestrais_da_anp(pagina, _DO_SEMESTRE[grupo])
        if not 0 < semestres <= len(por_semestre):
            _recusar("A página da ANP não tem os semestres pedidos")
        for semestre in list(por_semestre)[:semestres]:
            nome = nome_do_arquivo(por_semestre[semestre])
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.(?:csv|zip)", nome):
                _recusar("Um arquivo semestral da ANP tem nome fora do esperado")
            escolhidos[f"anp/{nome}"] = por_semestre[semestre]
        fim = _ultimo_mes(max(por_semestre))
        escolhidos |= {f"anp/{mes}-{grupo}.csv": endereco for (mes, de), endereco in sorted(mensais.items()) if de == grupo and mes > fim}
    return escolhidos


_SEMESTRAL = re.compile(r"anp/(ca|glp)-([0-9]{4})-0([12])\.(?:csv|zip)")
_MENSAL = re.compile(rf"anp/([0-9]{{4}}-(?:0[1-9]|1[0-2]))-({'|'.join(GRUPOS)})\.csv")


def escolher_da_pasta(manifesto: Iterable[str]) -> list[str]:
    """Os CSV e zip da ANP que estão no manifesto, sem os mensais que o último semestre do grupo já cobre.

    É a regra de `escolher_da_anp`, pelo nome dos arquivos. O que tem outro nome fica: se repetir um mês, a leitura para e diz qual é.
    """
    nomes = [nome for nome in manifesto if nome.startswith("anp/") and nome.endswith((".csv", ".zip"))]
    fins: dict[str, str] = {}
    for achado in filter(None, map(_SEMESTRAL.fullmatch, nomes)):
        fins[achado[1]] = max(fins.get(achado[1], ""), _ultimo_mes(f"{achado[2]}-{achado[3]}"))

    def coberto(nome: str) -> bool:
        achado = _MENSAL.fullmatch(nome)
        return achado is not None and achado[1] <= fins.get(_DO_SEMESTRE[achado[2]], "")

    return [nome for nome in nomes if not coberto(nome)]


def baixar_da_anp(pasta: Path, coletor: Coletor, semestres: int = SEMESTRES) -> list[str]:
    """Traz para a pasta os arquivos que faltam e devolve os nomes de todos os escolhidos. Para antes do primeiro se o teto não basta."""
    resposta = coletor.obter(PAGINA_DA_ANP, usar_cache=False)
    if resposta.status != 200:
        raise FonteNaoEntregou(f"A página da ANP respondeu {resposta.status}" if resposta.status else "A conexão com a página da ANP falhou")
    escolhidos, manifesto = escolher_da_anp(resposta.texto(), semestres), ler_manifesto(pasta)
    faltam = [nome for nome in escolhidos if not integro(pasta, nome, manifesto)]
    livres = coletor.catalogo["fontes"][DOMINIO]["teto"] - coletor.orcamento().get(DOMINIO, {}).get("requisicoes", 0)
    if len(faltam) > livres:
        _recusar(f"Faltam {len(faltam)} arquivos da ANP e só cabem {livres} pedidos no teto da fonte: use menos semestres")
    for nome in faltam:
        trazer(pasta, nome, escolhidos[nome], coletor, manifesto)
    return list(escolhidos)


# ---------- ANP: leitura ----------

CABECALHO_DA_ANP = ("Regiao - Sigla", "Estado - Sigla", "Municipio", "Revenda", "CNPJ da Revenda", "Nome da Rua", "Numero Rua", "Complemento",
                    "Bairro", "Cep", "Produto", "Data da Coleta", "Valor de Venda", "Valor de Compra", "Unidade de Medida", "Bandeira")
UFS = frozenset("AC AL AM AP BA CE DF ES GO MA MG MS MT PA PB PE PI PR RJ RN RO RR RS SC SE SP TO".split())
UNIDADE_DO_PRODUTO = {"GASOLINA": LITRO, "GASOLINA ADITIVADA": LITRO, "ETANOL": LITRO, "DIESEL": LITRO, "DIESEL S10": LITRO, "GNV": METRO_CUBICO,
                      "GLP": BOTIJAO}
UNIDADES_DA_ANP = {"R$ / litro": LITRO, "R$ / m³": METRO_CUBICO, "R$ / m3": METRO_CUBICO, "R$ / 13 kg": BOTIJAO}

# Códigos do catálogo do Compras.gov.br cuja descrição é a do produto que a ANP pesquisa. Ficam de fora, de propósito: diesel sem teor de
# enxofre (461552) ou com 50 mg/kg (461549), gasolina aditivada de octanagem 91 e 95 (461507 e 461508), de aviação e diesel marítimo. O código do
# GLP doméstico serve ao botijão de 13 e ao de 45 kg: quem separa é a unidade.
PRODUTO_DO_CODIGO = {461506: "GASOLINA", 461548: "DIESEL S10", 477915: "DIESEL", 461652: "GLP"}

_DATA = re.compile(r"([0-9]{2})/([0-9]{2})/([0-9]{4})")


class Coleta(NamedTuple):
    """Um preço de bomba. `posto` é um número de ordem que só vale para a leitura que o criou."""
    produto: str
    uf: str
    municipio: str
    dia: date
    preco: float
    unidade: str
    posto: int


class ResumoDaAnp(NamedTuple):
    mes: str
    uf: str
    produto: str
    unidade: str
    mediana: float
    q1: float
    q3: float
    minimo: float
    maximo: float
    coletas: int
    postos: int


def _dia(texto: str, onde: str) -> date:
    achado = _DATA.fullmatch(texto.strip())
    try:
        return date(int(achado[3]), int(achado[2]), int(achado[1]))
    except (TypeError, ValueError):
        _recusar(f"{onde}: a data não é um dia no formato DD/MM/AAAA")


@contextmanager
def _csv_da_anp(caminho: Path) -> Iterator[licitacon.LinhasComTeto]:
    """As linhas do CSV, desde o cabeçalho e sem guardar nenhuma. O teto por linha é o do leitor do LicitaCon."""
    nome = Path(caminho).name
    try:
        if zipfile.is_zipfile(caminho):
            with zipfile.ZipFile(caminho) as pacote:
                membros = [membro for membro in pacote.infolist() if not membro.is_dir()]
                if len(membros) != 1 or not membros[0].filename.lower().endswith(".csv") or membros[0].file_size > LIMITE_ABERTO \
                        or membros[0].flag_bits & 1:
                    _recusar("O zip da ANP não tem um CSV só, sem senha e de tamanho razoável")
                if membros[0].compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    _recusar("O arquivo da ANP não é um zip íntegro")
                with pacote.open(membros[0]) as bruto, io.TextIOWrapper(bruto, encoding="utf-8-sig", newline="") as texto:
                    yield licitacon.LinhasComTeto(texto, nome, ";")
        else:
            with Path(caminho).open(encoding="utf-8-sig", newline="") as texto:
                yield licitacon.LinhasComTeto(texto, nome, ";")
    except licitacon.LicitaconInvalido as erro:
        _recusar(str(erro))
    except OSError:
        _recusar("O arquivo da ANP não pôde ser lido")
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError):
        _recusar("O arquivo da ANP não é um zip íntegro")
    except (UnicodeDecodeError, csv.Error):
        _recusar("O arquivo da ANP não é um CSV em UTF-8")


def ler_anp(caminhos: Iterable[Path]) -> Iterator[Coleta]:
    """As coletas de um ou mais arquivos. O mesmo mês de um produto em dois arquivos para a leitura: as coletas contariam em dobro."""
    postos: dict[str, int] = {}
    ja_lidos: set[tuple[str, int, int]] = set()
    for caminho in caminhos:
        deste, vistas = set(), set()
        with _csv_da_anp(caminho) as linhas:
            if tuple(next(linhas, ())) != CABECALHO_DA_ANP:
                _recusar(f"{Path(caminho).name}: o cabeçalho não é o esperado")
            for campos in linhas:
                onde = f"{Path(caminho).name}, linha {linhas.line_num}"
                if len(campos) != len(CABECALHO_DA_ANP):
                    _recusar(f"{onde}: número de colunas diferente do cabeçalho")
                if not any(campos):
                    continue  # o semestre 2025-1 termina com 9.114 linhas só de separadores
                linha = dict(zip(CABECALHO_DA_ANP, campos))
                produto, uf, unidade = linha["Produto"], linha["Estado - Sigla"], UNIDADES_DA_ANP.get(linha["Unidade de Medida"])
                if produto not in UNIDADE_DO_PRODUTO or uf not in UFS:
                    _recusar(f"{onde}: produto ou UF fora do contrato")
                if unidade != UNIDADE_DO_PRODUTO[produto]:
                    _recusar(f"{onde}: a unidade não é a do produto")
                cnpj = re.sub(r"[ ./-]", "", linha["CNPJ da Revenda"])
                if not re.fullmatch(r"[0-9A-Z]{12}[0-9]{2}", cnpj):
                    _recusar(f"{onde}: o identificador do posto não tem o formato de CNPJ")
                dia, posto = _dia(linha["Data da Coleta"], onde), postos.setdefault(cnpj, len(postos))
                if (produto, dia.year, dia.month) in ja_lidos:
                    _recusar(f"{onde}: outro arquivo já trouxe esse produto nesse mês")
                if (posto, produto, dia) in vistas:
                    _recusar(f"{onde}: o mesmo posto, produto e dia já apareceu no arquivo")
                vistas.add((posto, produto, dia))
                deste.add((produto, dia.year, dia.month))
                yield Coleta(produto, uf, linha["Municipio"].strip(), dia, _preco(linha["Valor de Venda"], onde), unidade, posto)
        ja_lidos |= deste


def agregar_anp(coletas: Iterable[Coleta]) -> dict[tuple[str, str, str], ResumoDaAnp]:
    """Resumo por (mês, UF, produto). Cada coleta pesa igual: não é a média que a ANP publica, que é ponderada."""
    precos: dict[tuple[str, str, str], array] = {}
    postos: dict[tuple[str, str, str], set[int]] = {}
    for coleta in coletas:
        chave = (f"{coleta.dia:%Y-%m}", coleta.uf, coleta.produto)
        precos.setdefault(chave, array("d")).append(coleta.preco)
        postos.setdefault(chave, set()).add(coleta.posto)
    resumos = {}
    for chave in sorted(precos):
        ordenados = sorted(precos[chave])
        q1, mediana, q3 = (_arredondar(estatistica.quantil(ordenados, fracao)) for fracao in (0.25, 0.5, 0.75))
        resumos[chave] = ResumoDaAnp(*chave, UNIDADE_DO_PRODUTO[chave[2]], mediana, q1, q3, _arredondar(ordenados[0]), _arredondar(ordenados[-1]),
                                     len(ordenados), len(postos[chave]))
    return resumos


# ---------- ANP: resumos em JSON ----------

VERSAO_FORMATO = 1
FONTE_DA_ANP = "ANP, levantamento de preços de combustíveis"
_CAMPOS_DA_SERIE = ("versao_formato", "fonte", "pagina", "minimo_de_postos", "mes_min", "mes_max", "coletado_em", "arquivos", "resumos",
                    "sha256_conteudo")
_CAMPOS_DO_ARQUIVO = {"arquivo", "url", "bytes", "sha256", "coletado_em"}
_MES = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
_HORA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_URL = re.compile(re.escape(GOV) + r"/[A-Za-z0-9._~/@%-]+")


@dataclass(frozen=True)
class SerieDaAnp:
    """Resumos que podem servir de referência, com os arquivos de onde saíram. Nada aqui diz qual posto foi pesquisado."""
    resumos: dict[tuple[str, str, str], ResumoDaAnp]
    arquivos: tuple[dict, ...]

    @cached_property
    def meses(self) -> dict[str, frozenset[str]]:
        """Meses que a série tem de cada produto. Num mês daqui, UF sem resumo é UF com postos de menos."""
        meses = defaultdict(set)
        for mes, _, produto in self.resumos:
            meses[produto].add(mes)
        return {produto: frozenset(quais) for produto, quais in meses.items()}

    @cached_property
    def conteudo(self) -> dict:
        """O que vai para o arquivo e para o site, com o resumo criptográfico do resto."""
        meses = sorted({mes for mes, _, _ in self.resumos})
        campos = {"versao_formato": VERSAO_FORMATO, "fonte": FONTE_DA_ANP, "pagina": PAGINA_DA_ANP, "minimo_de_postos": MINIMO_DE_POSTOS,
                  "mes_min": meses[0], "mes_max": meses[-1], "coletado_em": max(arquivo["coletado_em"] for arquivo in self.arquivos),
                  "arquivos": list(self.arquivos), "resumos": [resumo._asdict() for _, resumo in sorted(self.resumos.items())]}
        canonico = json.dumps(campos, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return {**campos, "sha256_conteudo": hashlib.sha256(canonico.encode("utf-8")).hexdigest()}

    def procedencia(self) -> dict:
        return {campo: self.conteudo[campo] for campo in ("mes_min", "mes_max", "coletado_em", "sha256_conteudo")}


def _resumo_valido(resumo: ResumoDaAnp) -> bool:
    precos = (resumo.minimo, resumo.q1, resumo.mediana, resumo.q3, resumo.maximo)
    return (all(isinstance(texto, str) for texto in (resumo.mes, resumo.uf, resumo.produto, resumo.unidade))
            and _MES.fullmatch(resumo.mes) is not None and resumo.uf in UFS
            and UNIDADE_DO_PRODUTO.get(resumo.produto) == resumo.unidade is not None
            and all(type(preco) is float and 0 < preco < math.inf for preco in precos) and list(precos) == sorted(precos)
            and type(resumo.postos) is type(resumo.coletas) is int and MINIMO_DE_POSTOS <= resumo.postos <= resumo.coletas)


def _arquivo_valido(arquivo) -> bool:
    return (isinstance(arquivo, dict) and set(arquivo) == _CAMPOS_DO_ARQUIVO
            and all(isinstance(arquivo[campo], str) for campo in _CAMPOS_DO_ARQUIVO - {"bytes"})
            and re.fullmatch(r"[A-Za-z0-9._-]+", arquivo["arquivo"]) is not None and _URL.fullmatch(arquivo["url"]) is not None
            and _SHA256.fullmatch(arquivo["sha256"]) is not None and _HORA.fullmatch(arquivo["coletado_em"]) is not None
            and type(arquivo["bytes"]) is int and arquivo["bytes"] > 0)


def montar_anp(resumos: Iterable[ResumoDaAnp], arquivos: Iterable[dict]) -> SerieDaAnp:
    """A série com os resumos que têm postos suficientes. Os outros ficam de fora, e as páginas dizem que faltou posto."""
    serie = SerieDaAnp({(r.mes, r.uf, r.produto): r for r in resumos if r.postos >= MINIMO_DE_POSTOS}, tuple(arquivos))
    if not serie.resumos or not serie.arquivos:
        _recusar("Os arquivos da ANP não deram nenhum resumo com postos suficientes")
    if not all(map(_arquivo_valido, serie.arquivos)):
        _recusar("A série da ANP não diz direito de onde veio")
    return serie


def resumir_da_anp(pasta: Path, nomes: Iterable[str]) -> SerieDaAnp:
    """A série feita com arquivos já baixados, conferidos com o manifesto da pasta. Não usa a rede."""
    pasta, nomes, manifesto = Path(pasta), sorted(nomes), ler_manifesto(pasta)
    if not nomes or not all(integro(pasta, nome, manifesto) for nome in nomes):
        _recusar("Falta um arquivo da ANP na pasta, ou ele não bate com o manifesto")
    arquivos = [{"arquivo": nome.rsplit("/", 1)[-1],
                 **{campo: manifesto[nome].get(campo) for campo in ("url", "bytes", "sha256", "coletado_em")}} for nome in nomes]
    if not all(map(_arquivo_valido, arquivos)):  # antes da leitura, que demora
        _recusar(f"O {MANIFESTO} da pasta não diz direito de onde veio um arquivo da ANP")
    return montar_anp(agregar_anp(ler_anp(pasta / nome for nome in nomes)).values(), arquivos)


def salvar_anp(serie: SerieDaAnp, caminho: Path) -> None:
    """Grava a série num JSON, em `dados/` ou fora de qualquer repositório. A gravação é inteira ou nenhuma."""
    caminho = Path(caminho).resolve()
    if caminho.suffix != ".json" or em_pasta_versionada(caminho):
        raise ValueError("A série da ANP vai para um arquivo .json em dados/ ou fora de qualquer repositório")
    caminho.parent.mkdir(parents=True, exist_ok=True)
    provisorio = caminho.with_suffix(".tmp")
    texto = json.dumps(serie.conteudo, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    try:
        provisorio.write_text(texto + "\n", encoding="utf-8", newline="\n")
        provisorio.replace(caminho)
    finally:
        provisorio.unlink(missing_ok=True)


def _sem_chave_repetida(pares: list[tuple[str, object]]) -> dict:
    if len({chave for chave, _ in pares}) != len(pares):
        raise ValueError
    return dict(pares)


def carregar_anp(caminho: Path) -> SerieDaAnp:
    """A série de um arquivo de `salvar_anp`, conferida inteira de novo. O conteúdo tem de dar o mesmo resumo criptográfico."""
    try:
        conteudo = json.loads(Path(caminho).read_text(encoding="utf-8"), object_pairs_hook=_sem_chave_repetida)
    except OSError:
        _recusar("O arquivo da ANP não pôde ser lido; gere com 'python -m observatorio.referencias baixar-anp'")
    except (ValueError, RecursionError):
        _recusar("O arquivo da ANP não é um JSON válido")
    if not isinstance(conteudo, dict) or set(conteudo) != set(_CAMPOS_DA_SERIE) or type(conteudo["versao_formato"]) is not int \
            or conteudo["versao_formato"] != VERSAO_FORMATO:
        _recusar("O arquivo da ANP não é deste formato")
    arquivos, linhas = conteudo["arquivos"], conteudo["resumos"]
    if not isinstance(arquivos, list) or not arquivos or not all(map(_arquivo_valido, arquivos)):
        _recusar("O arquivo da ANP não diz direito de onde veio")
    if not isinstance(linhas, list) or not linhas or not all(isinstance(linha, dict) and set(linha) == set(ResumoDaAnp._fields) for linha in linhas):
        _recusar("O arquivo da ANP tem um resumo com outros campos")
    resumos = [ResumoDaAnp(**linha) for linha in linhas]
    if not all(map(_resumo_valido, resumos)):
        _recusar("O arquivo da ANP tem um resumo fora do contrato")
    serie = montar_anp(resumos, arquivos)
    if serie.conteudo != conteudo:
        _recusar("O conteúdo do arquivo da ANP não bate com o resumo criptográfico dele")
    return serie


# ---------- planilha XLSX, sem dependência ----------

_FOLHA = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_RELACAO = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PACOTE = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_CELULA = re.compile(r"([A-Z]{1,3})[0-9]+")
_ASSINATURA_DO_XLS = bytes((0xD0, 0xCF, 0x11, 0xE0))


def _conferir_xml(pacote: zipfile.ZipFile, nome: str) -> None:
    """Declaração de tipo num XML permite entidade que cresce sem fim ou lê arquivo local. Planilha não precisa disso."""
    resto = b""
    with pacote.open(nome) as bruto:
        while bloco := bruto.read(1 << 20):
            trecho = resto + bloco
            if b"<!DOCTYPE" in trecho or b"\x00" in trecho:
                _recusar("A planilha tem um XML com declaração de tipo ou em codificação inesperada")
            resto = trecho[-16:]


def _elementos(pacote: zipfile.ZipFile, nome: str, marca: str) -> Iterator[ElementTree.Element]:
    """Os elementos com a marca, um por vez, sem guardar os que já passaram."""
    _conferir_xml(pacote, nome)
    with pacote.open(nome) as bruto:
        raiz = None
        for evento, elemento in ElementTree.iterparse(bruto, events=("start", "end")):
            if raiz is None:
                raiz = elemento
            if evento == "end" and elemento.tag == marca:
                yield elemento
                raiz.clear()


def _texto(elemento: ElementTree.Element) -> str:
    """Texto de uma célula, inteiro ou em pedaços formatados. A leitura fonética, que alguns editores guardam ao lado, não entra."""
    pedacos = [filho if filho.tag == _FOLHA + "t" else filho.find(_FOLHA + "t") for filho in elemento if filho.tag in (_FOLHA + "t", _FOLHA + "r")]
    return "".join(pedaco.text or "" for pedaco in pedacos if pedaco is not None)


class Planilha:
    """Leitura mínima de um XLSX: o texto de cada célula preenchida, linha a linha."""

    def __init__(self, pacote: zipfile.ZipFile):
        self._pacote, nomes = pacote, set(pacote.namelist())
        if sum(membro.file_size for membro in pacote.infolist()) > LIMITE_ABERTO or "xl/workbook.xml" not in nomes:
            _recusar("O arquivo não é uma planilha XLSX de tamanho razoável")
        if any(membro.flag_bits & 1 for membro in pacote.infolist()):
            _recusar("A planilha tem conteúdo protegido por senha")
        if any(membro.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for membro in pacote.infolist()):
            _recusar("O arquivo não é uma planilha XLSX válida")
        relacoes = _elementos(pacote, "xl/_rels/workbook.xml.rels", _PACOTE + "Relationship")
        destinos = {relacao.get("Id"): relacao.get("Target", "") for relacao in relacoes}
        self.folhas = {}
        for folha in _elementos(pacote, "xl/workbook.xml", _FOLHA + "sheet"):
            destino = destinos.get(folha.get(_RELACAO + "id"), "")
            self.folhas[folha.get("name")] = destino.removeprefix("/") if destino.startswith("/") else f"xl/{destino}"
        comuns = _elementos(pacote, "xl/sharedStrings.xml", _FOLHA + "si") if "xl/sharedStrings.xml" in nomes else ()
        self._textos = [_texto(texto) for texto in comuns]

    def linhas(self, folha: str) -> Iterator[tuple[int, dict[str, str]]]:
        """Número da linha e o texto por letra de coluna. Número vem como está no arquivo, com ponto decimal."""
        if folha not in self.folhas:
            _recusar("A planilha não tem a aba esperada")
        for posicao, linha in enumerate(_elementos(self._pacote, self.folhas[folha], _FOLHA + "row"), 1):
            celulas, numero = {}, linha.get("r")
            if numero is not None and (not _INTEIRO.fullmatch(numero) or numero.startswith("0")):
                _recusar("A planilha tem uma linha com número inválido")
            for celula in linha.iter(_FOLHA + "c"):
                coluna, valor = _CELULA.fullmatch(celula.get("r") or ""), celula.find(_FOLHA + "v")
                if coluna is None:
                    _recusar("A planilha tem uma célula sem posição")
                if celula.get("t") == "inlineStr":
                    embutido = celula.find(_FOLHA + "is")
                    if embutido is None:
                        _recusar("A planilha tem uma célula de texto embutido sem o texto")
                    celulas[coluna[1]] = _texto(embutido)
                elif valor is not None and valor.text is not None:
                    celulas[coluna[1]] = self._texto_comum(valor.text) if celula.get("t") == "s" else valor.text
            yield posicao if numero is None else int(numero), celulas

    def _texto_comum(self, indice: str) -> str:
        """O índice é conferido antes do uso: um negativo leria, sem erro, o texto de outra célula."""
        if not _INTEIRO.fullmatch(indice) or int(indice) >= len(self._textos):
            _recusar("A planilha aponta para um texto comum que não existe")
        return self._textos[int(indice)]


@contextmanager
def abrir_planilha(caminho: Path) -> Iterator[Planilha]:
    try:
        with Path(caminho).open("rb") as bruto:
            if bruto.read(4) == _ASSINATURA_DO_XLS:
                _recusar("O arquivo é um .xls antigo, em formato binário, que não é lido aqui: use a edição em .xlsx")
        with zipfile.ZipFile(caminho) as pacote:
            yield Planilha(pacote)
    except OSError:
        _recusar("A planilha não pôde ser lida")
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, ElementTree.ParseError, KeyError, IndexError, AttributeError,
            UnicodeDecodeError):
        _recusar("O arquivo não é uma planilha XLSX válida")


# ---------- CMED ----------

ABA_DO_CABECALHO, ABA_DA_LISTA = "Cabeçalho", "Lista PMVG"
SEM_IMPOSTOS = "sem impostos"
ALIQUOTAS = (SEM_IMPOSTOS, "0%", *(f"{taxa}%{area}" for taxa in ("12", "17", "17,5", "18", "19", "19,5", "20", "20,5", "21", "22", "22,5", "23")
                                   for area in ("", " ALC")))  # ALC: área de livre comércio
COLUNAS_DA_CMED = ("SUBSTÂNCIA", "CÓDIGO GGREM", "REGISTRO", "EAN 1", "EAN 2", "EAN 3", "PRODUTO", "APRESENTAÇÃO",
                   "TIPO DE PRODUTO (STATUS DO PRODUTO)", "REGIME DE PREÇO", "RESTRIÇÃO HOSPITALAR", "CAP", "CONFAZ 87", "ICMS 0%",
                   "ANÁLISE RECURSAL")
REGULADO, LIBERADO = "Regulado", "Liberado"
_PUBLICADA = re.compile(r"Publicada em ([0-9]{2}/[0-9]{2}/[0-9]{4})\b")
_SIM_OU_NAO = {"Sim": True, "Não": False}
# Uma forma sólida só, sem outra quantidade antes: "50 MG + 12,5 MG COM ... X 30" é uma associação; "... X 7 + 180 MG COM ... X 21", um kit.
_SOLIDO = re.compile(r"(?:(?!\b(?:COM|CAP|DRG|X)\b).)*\b(COM|CAP|DRG)\b([^0-9+]*) X ([0-9]{1,4})(?: \(EMB (?:HOSP|FRAC|MULT)\))?")
_UNIDADE_DO_SOLIDO = {"COM": COMPRIMIDO, "CAP": CAPSULA, "DRG": DRAGEA}


@dataclass(frozen=True, slots=True)
class Apresentacao:
    """Um medicamento numa embalagem. `pf` e `pmvg` seguem a ordem de ALIQUOTAS."""
    substancias: tuple[str, ...]
    produto: str
    apresentacao: str
    ggrem: str
    registro: str | None
    eans: tuple[str, ...]
    tipo: str | None
    regime: str
    restricao_hospitalar: bool
    cap: bool
    confaz_87: bool
    icms_zero: bool
    analise_recursal: str | None
    pf: tuple[float, ...] = field(repr=False)
    pmvg: tuple[float, ...] = field(repr=False)


@dataclass(frozen=True)
class ListaDaCmed:
    publicada_em: date
    apresentacoes: tuple[Apresentacao, ...] = field(repr=False)

    def por_ggrem(self, codigo: str) -> Apresentacao | None:
        return next((item for item in self.apresentacoes if item.ggrem == codigo), None)

    def por_ean(self, ean: str) -> tuple[Apresentacao, ...]:
        """Pode haver mais de uma: a lista repete EAN em apresentações diferentes."""
        return tuple(item for item in self.apresentacoes if ean in item.eans)


def _titulo(texto: str) -> str:
    """O nome de uma coluna sem os espaços que mudam de uma para outra: "PF 0%" e "PMVG 0 %", "PF 12 %  ALC"."""
    return re.sub(r" %", "%", " ".join(texto.split()))


def _coluna_do_preco(familia: str, aliquota: str) -> str:
    return f'{familia} {"Sem Impostos" if aliquota == SEM_IMPOSTOS else aliquota}'


def _colunas(cabecalho: dict[str, str]) -> dict[str, str]:
    """Letra de cada coluna usada. Alíquota nova ou que sumiu para a leitura: alguém precisa saber que a tabela mudou."""
    letras: dict[str, str] = {}
    for letra, texto in cabecalho.items():
        if _titulo(texto) in letras:
            _recusar("A lista da CMED tem uma coluna repetida")
        letras[_titulo(texto)] = letra
    precos = {_coluna_do_preco(familia, aliquota) for familia in ("PF", "PMVG") for aliquota in ALIQUOTAS}
    if not set(COLUNAS_DA_CMED) <= set(letras) or {nome for nome in letras if nome.startswith(("PF ", "PMVG "))} != precos:
        _recusar("As colunas da lista da CMED não são as esperadas")
    return {nome: letras[nome] for nome in (*COLUNAS_DA_CMED, *precos)}


def ler_cmed(caminho: Path) -> ListaDaCmed:
    """A lista de preços fábrica e máximos de venda ao governo (PMVG). A lista ao consumidor (PMC) tem outras colunas e é recusada."""
    with abrir_planilha(caminho) as planilha:
        textos = [texto for _, celulas in planilha.linhas(ABA_DO_CABECALHO) for texto in celulas.values()]
        datas = {achado[1] for texto in textos if (achado := _PUBLICADA.match(texto.strip()))}
        if len(datas) != 1:
            _recusar("O cabeçalho da lista da CMED não diz quando ela foi publicada")
        linhas = planilha.linhas(ABA_DA_LISTA)
        colunas = _colunas(next(linhas, (0, {}))[1])
        apresentacoes = tuple(_apresentacao(celulas, colunas, f"linha {numero}") for numero, celulas in linhas)
    if not apresentacoes or len({item.ggrem for item in apresentacoes}) != len(apresentacoes):
        _recusar("A lista da CMED está vazia ou repete um código GGREM")
    return ListaDaCmed(_dia(datas.pop(), "data de publicação"), apresentacoes)


def _apresentacao(celulas: dict[str, str], colunas: dict[str, str], onde: str) -> Apresentacao:
    def valor(coluna: str) -> str | None:
        texto = " ".join(celulas.get(colunas[coluna], "").split())
        return None if texto in ("", "-") else texto

    def sim(coluna: str) -> bool:
        if valor(coluna) not in _SIM_OU_NAO:
            _recusar(f"{onde}: {coluna} não é Sim nem Não")
        return _SIM_OU_NAO[valor(coluna)]

    def precos(familia: str) -> tuple[float, ...]:
        # O asterisco marca apresentação isenta de ICMS. A informação está também em CONFAZ 87 e ICMS 0%.
        return tuple(_preco((valor(_coluna_do_preco(familia, aliquota)) or "").removesuffix("*"), f"{onde}, {familia}") for aliquota in ALIQUOTAS)

    substancia, produto, apresentacao, ggrem = (valor(coluna) for coluna in ("SUBSTÂNCIA", "PRODUTO", "APRESENTAÇÃO", "CÓDIGO GGREM"))
    eans = tuple(ean for ean in map(valor, ("EAN 1", "EAN 2", "EAN 3")) if ean)
    if not (substancia and produto and apresentacao) or not re.fullmatch(r"[0-9]{15}", ggrem or ""):
        _recusar(f"{onde}: falta a substância, o produto, a apresentação ou o código GGREM")
    if valor("REGIME DE PREÇO") not in (REGULADO, LIBERADO) or not all(re.fullmatch(r"[0-9]{8,14}", ean) for ean in eans):
        _recusar(f"{onde}: regime de preço ou EAN fora do contrato")
    pf, pmvg = precos("PF"), precos("PMVG")
    if any(governo > fabrica for fabrica, governo in zip(pf, pmvg)):
        _recusar(f"{onde}: o PMVG é maior que o PF")
    return Apresentacao(tuple(parte.strip() for parte in substancia.split(";")), produto, apresentacao, ggrem, valor("REGISTRO"), eans,
                        valor("TIPO DE PRODUTO (STATUS DO PRODUTO)"), valor("REGIME DE PREÇO"), sim("RESTRIÇÃO HOSPITALAR"), sim("CAP"),
                        sim("CONFAZ 87"), sim("ICMS 0%"), valor("ANÁLISE RECURSAL"), pf, pmvg)


def limite_para_o_governo(item: Apresentacao, aliquota: str) -> tuple[float, str] | None:
    """O valor máximo da embalagem numa venda ao governo e a coluna de onde ele sai. None quando o preço é liberado."""
    if aliquota not in ALIQUOTAS:
        raise ValueError("Alíquota fora da lista da CMED")
    if item.regime == LIBERADO:
        return None
    return ((item.pmvg, "PMVG") if item.cap else (item.pf, "PF"))[0][ALIQUOTAS.index(aliquota)], "PMVG" if item.cap else "PF"


def unidades_na_embalagem(apresentacao: str) -> tuple[str, int] | None:
    """Unidade e quantidade de um sólido oral, ou None na dúvida.

    "500 MG COM REV CT BL AL PLAS X 30" são 30 comprimidos. Em "100 MG COM CT 50 STR X 10" não dá para saber se são 10 ou 500.
    """
    achado = _SOLIDO.fullmatch(" ".join(apresentacao.split()))
    return (_UNIDADE_DO_SOLIDO[achado[1]], int(achado[3])) if achado and int(achado[3]) else None


# ---------- comparação ----------

SEM_REFERENCIA = "não há referência para o produto nesse mês e lugar"
PRECO_INVALIDO = "o preço da compra não é um número maior que zero"
UNIDADE_DESCONHECIDA = "a unidade da compra não tem equivalente conhecido"
OUTRA_UNIDADE = "a unidade da compra não é a da referência"
OUTRA_DATA = "a compra é de fora do período da referência"
OUTRA_UF = "a compra é de outra UF"
OUTRA_ALIQUOTA = "a alíquota de ICMS da compra não é a da referência"

RESSALVA_DA_ANP = "preço de bomba da ANP: varejo no mês e na UF, não preço de licitação nem de atacado"

# Unidades escritas como nas duas consultas do Compras.gov.br. O que não está aqui não é comparado.
_UNIDADES_DA_COMPRA = {"L": LITRO, "LITRO": LITRO, "M3": METRO_CUBICO, "METRO CUBICO": METRO_CUBICO, "BOTIJAO 13 KG": BOTIJAO,
                       "COMPR": COMPRIMIDO, "COMPRIMIDO": COMPRIMIDO, "CAPSULA": CAPSULA, "DRAGEA": DRAGEA}


@dataclass(frozen=True)
class Referencia:
    """Um valor oficial e onde ele vale. `faixa` é do 1º ao 3º quartil na ANP; na CMED só tem o limite de cima."""
    fonte: str
    produto: str
    unidade: str
    valor: float
    faixa: tuple[float | None, float | None]
    de: date
    ate: date
    ressalva: str
    uf: str | None = None
    aliquota: str | None = None


class Compra(NamedTuple):
    """`unidade` é a unidade física, de `unidade_fisica`. A CMED pede a alíquota de ICMS; a ANP, a UF."""
    preco: float | None
    unidade: str | None
    dia: date | None
    uf: str | None = None
    aliquota: str | None = None


class Comparacao(NamedTuple):
    """`razao` é o preço da compra dividido pelo valor da referência, ou None com o `motivo`."""
    razao: float | None
    motivo: str | None
    valor_de_referencia: float | None = None
    faixa: tuple[float | None, float | None] | None = None
    unidade: str | None = None
    ressalva: str | None = None


FORA_DO_PERIODO, POUCOS_POSTOS, SEM_DATA_OU_UF = "fora_do_periodo", "poucos_postos", "sem_data_ou_uf"
MINIMO_DE_COMPARACOES = 5  # com menos, a página diz quantas são e não dá mediana da razão
_BOTIJAO_DE_13 = re.compile(r"(?:[A-Z][A-Z .-]*)?13(?:[.,]0+)? KG")


def unidade_compativel(produto: str, unidade: str) -> bool:
    """Se a unidade de fornecimento mede o que a ANP pesquisa: litro, ou exatamente 13 kg no GLP.

    O nome do recipiente não importa. A capacidade sim: o mesmo código é comprado em 45 kg, e sem capacidade não dá para saber.
    """
    if UNIDADE_DO_PRODUTO[produto] == BOTIJAO:
        return _BOTIJAO_DE_13.fullmatch(" ".join(sem_acentos(unidade).upper().split())) is not None
    return unidade_fisica(unidade) == UNIDADE_DO_PRODUTO[produto]


def comparar_grupo(codigo: int, unidade: str, linhas: list[dict], serie: SerieDaAnp) -> dict | None:
    """As compras de um código numa unidade contra a bomba do mesmo mês e da mesma UF. None quando o código não tem produto na ANP.

    `linhas` são só as que as estatísticas usam (`precos.comparavel`). O preço usado é o da compra, sem correção, porque o da ANP também é o da época.
    """
    produto = PRODUTO_DO_CODIGO.get(codigo)
    if produto is None or not linhas:
        return None
    base = {"produto": produto, "unidade": UNIDADE_DO_PRODUTO[produto], "precos": len(linhas),
            "unidade_compativel": unidade_compativel(produto, unidade)}
    if not base["unidade_compativel"]:
        return base
    razoes, fora, usadas = [], Counter(), Counter()
    for linha in linhas:
        if not linha["data"] or not linha["uf"]:
            fora[SEM_DATA_OU_UF] += 1
            continue
        mes, uf = linha["data"][:7], linha["uf"]
        if mes not in serie.meses.get(produto, ()):
            fora[FORA_DO_PERIODO] += 1
            continue
        compra = Compra(linha["preco"], UNIDADE_DO_PRODUTO[produto], date.fromisoformat(linha["data"]), uf)
        razao = comparar_com_referencia(compra, referencia_da_anp(serie.resumos, mes, uf, produto)).razao
        if razao is None:
            fora[POUCOS_POSTOS] += 1
            continue
        razoes.append(razao)
        usadas[(mes, uf)] += 1
    razoes.sort()
    quartis = {nome: round(estatistica.quantil(razoes, fracao), 4) for nome, fracao in (("q1", 0.25), ("mediana", 0.5), ("q3", 0.75))} \
        if len(razoes) >= MINIMO_DE_COMPARACOES else None
    referencias = []
    for mes, uf in sorted(usadas, reverse=True):
        resumo = serie.resumos[(mes, uf, produto)]
        referencias.append({"mes": mes, "uf": uf, "precos": usadas[(mes, uf)],
                            **{campo: getattr(resumo, campo) for campo in ("mediana", "q1", "q3", "postos", "coletas")}})
    return {**base, "comparados": len(razoes), "razao": quartis, "referencias": referencias,
            "sem_referencia": {motivo: fora[motivo] for motivo in (FORA_DO_PERIODO, POUCOS_POSTOS, SEM_DATA_OU_UF)}}


def unidade_fisica(texto: str | None) -> str | None:
    """"Botijão 13,00 KG", "L" e "COMPR" nas unidades daqui. None para o que não é uma medida só, como "UNIDADE", "FRASCO" e "CAIXA"."""
    escrita = " ".join(sem_acentos(str(texto or "")).upper().split())
    return _UNIDADES_DA_COMPRA.get(re.sub(r"([0-9]+)[.,]0+\b", r"\1", escrita))


def referencia_da_anp(resumos: dict[tuple[str, str, str], ResumoDaAnp], mes: str, uf: str, produto: str) -> Referencia | None:
    """O resumo do mês e da UF, ou None quando ele não existe ou tem postos de menos."""
    resumo = resumos.get((mes, uf, produto))
    if resumo is None or resumo.postos < MINIMO_DE_POSTOS:
        return None
    ano, numero = int(mes[:4]), int(mes[5:])
    return Referencia("ANP", produto, resumo.unidade, resumo.mediana, (resumo.q1, resumo.q3), date(ano, numero, 1),
                      date(ano, numero, monthrange(ano, numero)[1]), RESSALVA_DA_ANP, uf=uf)


def referencia_da_cmed(lista: ListaDaCmed, item: Apresentacao, aliquota: str, unidade: str, ate: date) -> Referencia | None:
    """O limite de uma apresentação, por embalagem ou por comprimido, cápsula ou drágea. None se não há limite ou não dá para dividir.

    `ate` é o último dia em que se sabe que a lista valia: a véspera da seguinte ou, na mais nova, o dia em que foi baixada.
    """
    limite = limite_para_o_governo(item, aliquota)
    conteudo = (EMBALAGEM, 1) if unidade == EMBALAGEM else unidades_na_embalagem(item.apresentacao)
    if limite is None or conteudo is None or conteudo[0] != unidade:
        return None
    if ate < lista.publicada_em:
        raise ValueError("O fim da vigência é anterior à publicação da lista")
    valor = _arredondar(limite[0] / conteudo[1])
    ressalva = f"{limite[1]} da CMED com ICMS {aliquota}: limite regulatório de venda ao governo, não preço de mercado"
    if item.icms_zero or item.confaz_87:
        ressalva += "; a lista marca a apresentação como isenta de ICMS, e a alíquota depende do estado"
    if item.analise_recursal:
        ressalva += "; a lista traz uma nota sobre este preço em Análise Recursal"
    return Referencia("CMED", item.produto, unidade, valor, (None, valor), lista.publicada_em, ate, ressalva, aliquota=aliquota)


def comparar_com_referencia(compra: Compra, referencia: Referencia | None) -> Comparacao:
    """Razão entre os dois preços, se eles medem a mesma coisa. A ressalva acompanha também a recusa."""
    if referencia is None or not _preco_valido(referencia.valor):
        return Comparacao(None, SEM_REFERENCIA)
    recusas = ((not _preco_valido(compra.preco), PRECO_INVALIDO), (compra.unidade is None, UNIDADE_DESCONHECIDA),
               (compra.unidade != referencia.unidade, OUTRA_UNIDADE),
               (compra.dia is None or not referencia.de <= compra.dia <= referencia.ate, OUTRA_DATA),
               (referencia.uf is not None and compra.uf != referencia.uf, OUTRA_UF),
               (referencia.aliquota is not None and compra.aliquota != referencia.aliquota, OUTRA_ALIQUOTA))
    motivo = next((texto for recusa, texto in recusas if recusa), None)
    razao = None if motivo else round(compra.preco / referencia.valor, 4)
    if razao == math.inf:  # o preço é tão grande que a divisão não cabe num número
        razao, motivo = None, PRECO_INVALIDO
    return Comparacao(razao, motivo, referencia.valor, referencia.faixa, referencia.unidade, referencia.ressalva)


# ---------- linha de comando ----------

def main(argumentos: list[str] | None = None) -> int:
    from observatorio import coletar  # aqui dentro porque coletar.py importa exportar.py, que importa este módulo
    leitor = argparse.ArgumentParser(prog="python -m observatorio.referencias", description=__doc__.splitlines()[0])
    comandos = leitor.add_subparsers(dest="comando", required=True)
    b = comandos.add_parser("baixar-anp", help="baixa da ANP o que falta na pasta e grava os resumos (usa a rede)")
    b.add_argument("--semestres", type=int, default=SEMESTRES, help=f"quantos semestres, além dos meses depois do último (padrão: {SEMESTRES})")
    b.add_argument("--teto", type=int, help="máximo de requisições nesta execução (padrão: o do catálogo de fontes)")
    b.add_argument("--depois-de-bloqueio", action="store_true", help="volta a pedir depois de a fonte ter bloqueado")
    r = comandos.add_parser("resumir-anp", help="grava os resumos com os arquivos que já estão na pasta (sem rede)")
    r.add_argument("--so", nargs="+", metavar="ARQUIVO", help="nomes no manifesto; sem isto, os CSV e zip da ANP, menos os meses que um semestre já cobre")
    for comando in (b, r):
        comando.add_argument("--pasta", type=Path, required=True, help="pasta dos arquivos, em dados/ ou fora do repositório")
        comando.add_argument("--saida", type=Path, required=True, help="arquivo .json, em dados/ ou fora do repositório")
    opcoes = leitor.parse_args(argumentos)
    try:
        if em_pasta_versionada(opcoes.pasta) or em_pasta_versionada(opcoes.saida) or opcoes.saida.suffix != ".json":
            raise ValueError("A pasta e o arquivo .json da ANP precisam ficar em dados/ ou fora de qualquer repositório")
        if opcoes.comando == "baixar-anp":
            coletor = coletar.cliente_da_execucao(opcoes.pasta, DOMINIO, opcoes.teto, depois_de_bloqueio=opcoes.depois_de_bloqueio)
            nomes = baixar_da_anp(opcoes.pasta, coletor, opcoes.semestres)
        else:
            nomes = opcoes.so or escolher_da_pasta(ler_manifesto(opcoes.pasta))
        serie = resumir_da_anp(opcoes.pasta, nomes)
        salvar_anp(serie, opcoes.saida)
    except (FonteNaoEntregou, coleta.TetoAtingido, coleta.FalhaDeRede) as erro:
        print(f"{erro}. Rode o mesmo comando para continuar.", file=sys.stderr)
        return coletar.SAIDA_RETOMAVEL
    except (ValueError, coleta.ErroDeColeta) as erro:
        print(f"{'Fonte bloqueada: ' if isinstance(erro, coleta.FonteBloqueada) else ''}{erro}", file=sys.stderr)
        return coletar.SAIDA_ERRO
    print(json.dumps({**serie.procedencia(), "arquivos": len(serie.arquivos), "resumos": len(serie.resumos)}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
