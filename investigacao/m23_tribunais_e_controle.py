"""Medição 23: o que os tribunais de contas de São Paulo, do Rio Grande do Sul e da União publicam, e o Querido Diário.

Dois passos:

    python -m investigacao.m23_tribunais_e_controle baixar   # rede: só os tribunais e o Querido Diário; o arquivo do TCE-RS leva 20 minutos
    python -m investigacao.m23_tribunais_e_controle medir    # sem rede, cerca de cinco minutos

Só GET e só HTTPS, sem credencial. Os arquivos ficam em `dados/tribunais/`, fora do Git, com um manifesto, e as páginas e respostas pequenas, no
cache. O que já está neles não é pedido de novo. Compras.gov.br e Receita: nenhum pedido.

TCE-SP
------
Duas portas: a API de despesas, com um mês de quatro municípios, e os arquivos de licitações e de ajustes, com um mês e um semestre. A pergunta é
se alguma delas traz preço unitário pago. No arquivo de licitações, o valor da proposta vencedora é comparado com o preço unitário orçado e com o
total orçado do mesmo item: se fosse um deles, ficaria perto.

TCE-RS
------
O arquivo do LicitaCon de 2026, com todos os órgãos, lido por `observatorio/licitacon.py`. Para saber quanto dá para comparar sem código de
catálogo, os preços são juntados pelo texto da descrição e pela unidade, de dois jeitos: texto igual e mesmas palavras em qualquer ordem. Os
grupos passam pela regra da medição 22, a mesma conta feita nos materiais. O modelo da medição 19 diz para quantas descrições dá para
inferir a classe. A gasolina e o diesel S10 são comparados com o preço da bomba que a ANP mede no estado.

TCU
---
As listas de sanção são consultadas por POST, segundo a documentação do próprio tribunal. O POST não foi feito: só se registra o que responde a
um GET. O que o CEIS da medição 21 já traz do TCU é contado no arquivo que está em disco.

Querido Diário
--------------
Cobertura, formato, licença e tempo de resposta da API, no endereço novo.

O resultado traz contagens, proporções, cabeçalhos e nomes de colunas. As únicas descrições de item são as que se repetem em dez licitações ou
mais. O passo `medir` para antes de gravar se achar no texto o nome ou o documento de alguém dos arquivos lidos.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import sys
import time
import zipfile
import zlib
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path

from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao.amostra import SEMENTE, gerador
from investigacao.coleta import Coletor
from investigacao.comum import PASTA_DADOS, Medicao, gravar, proporcao
from investigacao.m20_referencias import quartis
from investigacao.m21_sancoes_fornecedores import chamadas, documentos_em
from investigacao.privacidade import FORMA_DE_CPF
from investigacao.texto import normalizar_unidade, sem_acentos
from observatorio import classificar, licitacon
from observatorio import referencias as ref
from observatorio import sancoes, servicos

PASTA = PASTA_DADOS / "tribunais"
CEIS = PASTA_DADOS / "sancoes"
MODELO = PASTA_DADOS / "derivado" / "modelo_classificacao.json"
ANP = PASTA_DADOS / "anp.json"

SP = "https://transparencia.tce.sp.gov.br"
SP_PAGINAS = {"apis": f"{SP}/apis", "conjuntos": f"{SP}/conjunto-de-dados"}
SP_MUNICIPIOS = ("adamantina", "bauru", "balsamo", "registro")  # dois pequenos, um médio e um grande
SP_DESPESAS = {municipio: f"{SP}/api/json/despesas/{municipio}/2025/3" for municipio in SP_MUNICIPIOS}
_SP_ARQUIVOS = f"{SP}/sites/default/files/conjunto-dados/licitacoes-contratos/"

RS = "https://dados.tce.rs.gov.br"
RS_BUSCA, RS_CONSULTA = f"{RS}/api/3/action/package_search", {"q": "title:licitacoes", "fq": "tags:Consolidado", "rows": 100}
RS_CONJUNTO = "licitacoes-consolidado-2026"

ARQUIVOS = {
    "tce_sp/layout-ajustes-licitacoes.pdf": _SP_ARQUIVOS + "layout-ajustes-licitacoes.pdf",
    "tce_sp/licitacao-2025-12.zip": _SP_ARQUIVOS + "licitacao-2025-12.zip",
    "tce_sp/ajustes-2025-2o-semestre.zip": _SP_ARQUIVOS + "ajustes-2025-2o-semestre.zip",
    "tce_rs/leiaute-licitacon-1.4.pdf": "https://tcers.tc.br/repo/cex/licitacon/cpt/eValidador_LicitaCon_Manual_Leiaute_1.4.pdf",
    "tce_rs/licitacoes_2026.csv.zip": f"{RS}/dados/licitacon/licitacao/ano/2026.csv.zip"}

TCU_DADOS_ABERTOS = "https://sites.tcu.gov.br/dados-abertos/"
TCU_PAGINAS = {"webservices": TCU_DADOS_ABERTOS + "webservices-tcu/", "termos": "https://portal.tcu.gov.br/termos-de-uso"}
TCU_INIDONEOS = "https://certidoes.apps.tcu.gov.br/api/publico/responsaveis-inidoneos"
TCU_ACORDAOS = "https://dados-abertos.apps.tcu.gov.br/api/acordao/recupera-acordaos?inicio=0&quantidade=5"

QD = "https://api.queridodiario.org.br"
QD_CONSULTAS = {"cidades": f"{QD}/cities?levels=3", "busca sem data": f"{QD}/gazettes?querystring=licitacao&size=1",
                "busca de dezembro": f"{QD}/gazettes?querystring=licitacao&published_since=2026-12-01&size=10&excerpt_size=100"}
QD_DOCUMENTACAO = "https://docs.queridodiario.ok.org.br/en/latest/"

# Pedidos feitos à mão até achar os endereços acima, com os redirecionamentos. `baixar` não os repete, mas eles contam no total. As outras
# páginas de TCU_DADOS_ABERTOS também contam.
EXPLORACAO = (
    f"{RS_BUSCA}?fq=tags%3AConsolidado&q=contratos&rows=50", f"{RS}/about", f"{RS}/dados/licitacon/licitacao/orgao/54400.csv.zip",
    "https://tcers.tc.br/repo/cex/licitacon/eValidador_LicitaCon_Manual_Leiaute_1.4.pdf",
    "https://tcers.tc.br/sistemas-de-controle-externo/?section=LICITACON",
    "https://portal.tcu.gov.br/carta-de-servicos/transparencia/dados-abertos-do-tcu",
    "https://portal.tcu.gov.br/responsabilizacao-publica/licitantes-inidoneos/",
    "https://portal.tcu.gov.br/responsabilizacao-publica/licitantes-inidoneos",
    "https://portal.tcu.gov.br/carta-de-servicos/certidoes/lista-de-licitantes-inidoneos", "https://portal.tcu.gov.br/sobre-o-portal/termos-de-uso",
    "https://certidoes.apps.tcu.gov.br/lista-inidoneos", "https://certidoes.apps.tcu.gov.br/assets/index-DsjM2iY3.js", f"{QD}/openapi.json",
    "https://docs.queridodiario.ok.org.br/en/latest/using/public-api.html")

MUNICIPIOS_DO_BRASIL = 5570  # contando o Distrito Federal
COMBUSTIVEIS = {"GASOLINA COMUM": "GASOLINA", "OLEO DIESEL S10": "DIESEL S10"}  # descrição no LicitaCon e produto na ANP
TAMANHO_DA_AMOSTRA = 20_000  # descrições do TCE-RS em que a classe é inferida
PERTO = (0.5, 1.5)           # a proposta "fica perto" de um valor orçado quando a razão está aqui


class MedicaoParada(RuntimeError):
    """Algo que não pode ir para o resultado, ou uma conta que não fecha."""


# ---------- rede ----------

def _das_paginas(m: Medicao) -> dict:
    """Tudo o que vai para o cache: páginas em texto e respostas em JSON."""
    def pagina(endereco: str) -> str:
        resposta = m.obter(endereco)
        if resposta.status != 200:
            raise MedicaoParada(f"Resposta {resposta.status} em {endereco}")
        return resposta.texto()

    return {"sp": {nome: pagina(endereco) for nome, endereco in SP_PAGINAS.items()},
            "despesas": {municipio: m.json(endereco) for municipio, endereco in SP_DESPESAS.items()},
            "rs": m.json(RS_BUSCA, RS_CONSULTA), "tcu": {nome: pagina(endereco) for nome, endereco in TCU_PAGINAS.items()},
            "acordaos": m.json(TCU_ACORDAOS), "qd": {nome: m.json(endereco) for nome, endereco in QD_CONSULTAS.items()},
            "documentacao_qd": pagina(QD_DOCUMENTACAO)}


def baixar(pasta: Path, coletor: Coletor | None = None) -> None:
    m = Medicao(coletor)
    _das_paginas(m)
    if TCU_INIDONEOS not in chamadas(m.coletor, [TCU_INIDONEOS]):  # a recusa não vai para o cache, mas está no registro
        m.obter(TCU_INIDONEOS)
    manifesto = ref.ler_manifesto(pasta)
    for nome, endereco in ARQUIVOS.items():
        ref.trazer(pasta, nome, endereco, m.coletor, manifesto)
    print(f"{len(ARQUIVOS)} arquivos em {pasta}", file=sys.stderr)


# ---------- peças comuns ----------

def _em_ordem(contagem: Counter, quantos: int | None = None) -> dict:
    ordenados = sorted(contagem.items(), key=lambda par: (-par[1], str(par[0])))
    return {str(chave): valor for chave, valor in ordenados[:quantos]}


def texto_visivel(pagina: str) -> str:
    sem_script = re.sub(r"<!--.*?-->|<script.*?</script>|<style.*?</style>", " ", pagina, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", sem_script).split())


def _tem(desenho: str, pagina: str) -> bool:
    return re.search(desenho, texto_visivel(pagina), re.I) is not None


# O sistema do TCE-RS está cadastrado como pessoa nos próprios dados, e o nome dele faz parte dos endereços.
NOMES_DE_SISTEMA = frozenset({"LICITACON"})


class Pessoas:
    """Nomes e documentos dos arquivos lidos, só na memória, para conferir que nenhum foi parar no resultado."""

    def __init__(self):
        self.nomes: set[str] = set()
        self.documentos: set[str] = set()

    def anotar(self, documento: str, nome: str) -> None:
        self.nomes |= {self._sem_acento(nome)} - NOMES_DE_SISTEMA
        self.documentos.add(re.sub(r"[^0-9A-Z]", "", documento.upper()))

    @staticmethod
    def _sem_acento(texto: str) -> str:
        return " ".join(sem_acentos(texto).upper().split())  # as descrições do resultado também saem sem acento

    def conferir(self, conteudo: str) -> None:
        """Para se o texto trouxer um nome inteiro, com ou sem acento, ou um documento, com ou sem pontuação. A mensagem não diz qual."""
        maiusculo, numeros = self._sem_acento(conteudo), documentos_em(conteudo)
        minimo = m16.TAMANHO_MINIMO_PARA_VARRER
        if sancoes._CPF_NO_TEXTO.search(conteudo) or any(len(documento) >= minimo and documento in numeros for documento in self.documentos) \
                or any(len(nome) >= minimo and nome in maiusculo and re.search(rf"(?<!\w){re.escape(nome)}(?!\w)", maiusculo) for nome in self.nomes):
            raise MedicaoParada("O resultado traria nome ou documento de alguém dos arquivos lidos; nada foi gravado")


# ---------- TCE-SP ----------

def descrever_despesas(respostas: dict[str, list[dict]], pessoas: Pessoas) -> dict:
    """As linhas da API de despesas, em contagens. O tipo do credor vem escrito antes do número dele."""
    linhas = [linha for resposta in respostas.values() for linha in resposta]
    credores = Counter()
    for linha in linhas:
        tipo, _, numero = linha["id_fornecedor"].rpartition(" - ")
        credores[f'{tipo}, {len(numero)} posições{", só algarismos" if numero.isdigit() else ""}'] += 1
        pessoas.anotar(numero, linha["nm_fornecedor"])
    de_pessoa = [linha for linha in linhas if "FÍSICA" in linha["id_fornecedor"]]
    return {
        "municipios": len(respostas), "linhas": len(linhas), "linhas_por_municipio": quartis([len(resposta) for resposta in respostas.values()], 0),
        "colunas": sorted({coluna for linha in linhas for coluna in linha}), "por_evento": _em_ordem(Counter(linha["evento"] for linha in linhas)),
        "identificador_do_credor": _em_ordem(credores), "parcela_de_pessoa_fisica": proporcao(len(de_pessoa), len(linhas)),
        "pessoa_fisica_com_nome": sum(1 for linha in de_pessoa if linha["nm_fornecedor"].strip())}


def _csv_do_zip(caminho: Path, separador: str) -> Iterator[tuple[str, list[str]]]:
    """Onde a linha está e os campos dela, a começar pelo cabeçalho. Os limites de tamanho são os do leitor do LicitaCon."""
    try:
        with zipfile.ZipFile(caminho) as pacote:
            membros = pacote.infolist()
            if len(membros) != 1:
                raise MedicaoParada(f"{caminho.name}: não tem um arquivo só")
            if membros[0].file_size > licitacon.LIMITE_ABERTO or membros[0].flag_bits & 1:
                raise MedicaoParada(f"{caminho.name}: tem senha ou é grande demais")
            if membros[0].compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise MedicaoParada(f"{caminho.name}: não é um zip íntegro") from None
            with pacote.open(membros[0]) as bruto, io.TextIOWrapper(bruto, encoding="utf-8-sig", newline="") as texto:
                for numero, campos in licitacon.com_teto(texto, caminho.name, separador):
                    yield f"{caminho.name}, linha {numero}", campos
    except licitacon.LicitaconInvalido as erro:
        raise MedicaoParada(str(erro)) from None
    except (UnicodeDecodeError, csv.Error):
        raise MedicaoParada(f"{caminho.name}: não é um CSV em UTF-8") from None
    except (OSError, zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError):
        raise MedicaoParada(f"{caminho.name}: não é um zip íntegro") from None


_NUMERO_BRASILEIRO = re.compile(r"-?(?:[0-9]{1,3}(?:\.[0-9]{3})+|[0-9]+)(?:,[0-9]+)?")


def _valor(texto: str, onde: str = "valor") -> float | None:
    """Número com vírgula decimal e ponto só de milhar, ou None se estiver vazio. O erro diz `onde`, nunca o conteúdo."""
    texto = texto.strip()
    if not texto:
        return None
    if _NUMERO_BRASILEIRO.fullmatch(texto) and not FORMA_DE_CPF.fullmatch(texto):
        valor = float(texto.replace(".", "").replace(",", "."))
        if math.isfinite(valor):
            return valor
    raise MedicaoParada(f"{onde}: não é um número com vírgula decimal")


SP_ITEM = ("Código da Licitação", "Descrição do objeto contratado", "Produto (item)", "Quantidade do objeto contratado (item)",
           "Valor unitário orçamento estimativo item", "Quantidade orçamento estimativo item")
VENCEDOR = "Classificado - Vencedor"


def descrever_licitacoes(caminho: Path, pessoas: Pessoas) -> dict:
    """O arquivo mensal de licitações: tamanho, repetição de linhas e a que se refere o valor da proposta."""
    linhas = _csv_do_zip(caminho, ";")
    _, colunas = next(linhas)
    onde = {coluna: posicao for posicao, coluna in enumerate(colunas)}
    vazias, participantes, resultados = Counter(), Counter(), Counter()
    licitacoes, municipios, itens = set(), set(), set()
    total = vencedoras = comparaveis = perto_do_unitario = perto_do_total = 0
    for lugar, linha in linhas:
        total += 1
        vazias.update(coluna for coluna, posicao in onde.items() if not linha[posicao].strip())
        licitacoes.add(linha[onde["Código da Licitação"]])
        municipios.add(linha[onde["Município"]])
        itens.add(hash(tuple(linha[onde[coluna]] for coluna in SP_ITEM)))
        documento, nome = linha[onde["CNPJ do participante candidato"]], linha[onde["Nome do participante candidato"]]
        participantes[m16.forma_do_identificador(documento)] += 1
        pessoas.anotar(documento, nome)
        resultados[linha[onde["Resultado da Habilitação"]] or "vazio"] += 1
        if linha[onde["Resultado da Habilitação"]] != VENCEDOR:
            continue
        vencedoras += 1
        proposta, unitario, quantidade = (_valor(linha[onde[coluna]], f"{lugar}, {coluna}") for coluna in (
            "Valor da Proposta", "Valor unitário orçamento estimativo item", "Quantidade orçamento estimativo item"))
        if proposta and unitario and quantidade and quantidade >= 5:  # com menos, o unitário e o total se confundem
            comparaveis += 1
            perto_do_unitario += PERTO[0] <= proposta / unitario <= PERTO[1]
            perto_do_total += PERTO[0] <= proposta / (unitario * quantidade) <= PERTO[1]
    with zipfile.ZipFile(caminho) as pacote:
        aberto = pacote.infolist()[0].file_size
    return {
        "bytes_do_zip": caminho.stat().st_size, "bytes_do_csv": aberto, "colunas": colunas, "linhas": total, "licitacoes": len(licitacoes),
        "municipios": len(municipios), "itens_distintos": len(itens), "linhas_por_item": round(total / len(itens), 1),
        "parcela_vazia_por_coluna": {coluna: proporcao(vazias[coluna], total) for coluna in colunas if vazias[coluna]},
        "participante_por_forma_do_documento": _em_ordem(participantes), "por_resultado": _em_ordem(resultados),
        "valor_da_proposta_vencedora": {
            "linhas_de_vencedor": vencedoras, "com_orcamento_do_item_e_quantidade_de_5_ou_mais": comparaveis,
            "perto_do_unitario_orcado": proporcao(perto_do_unitario, comparaveis), "perto_do_total_orcado": proporcao(perto_do_total, comparaveis),
            "longe_dos_dois": proporcao(comparaveis - perto_do_unitario - perto_do_total, comparaveis)}}


def descrever_ajustes(caminho: Path, pessoas: Pessoas) -> dict:
    """O arquivo de contratos: só o que diz se há preço por item."""
    linhas = _csv_do_zip(caminho, ";")
    _, colunas = next(linhas)
    onde = {coluna: posicao for posicao, coluna in enumerate(colunas)}
    total, contratos, formas = 0, set(), Counter()
    for _, linha in linhas:
        total += 1
        contratos.add(linha[onde["Código do Ajuste"]])
        documento = linha[onde["CNPJ da empresa contratada"]]
        formas[m16.forma_do_identificador(documento)] += 1
        pessoas.anotar(documento, linha[onde["Nome da empresa contratada"]])
    return {"colunas": colunas, "linhas": total, "contratos": len(contratos), "contratado_por_forma_do_documento": _em_ordem(formas)}


# ---------- TCE-RS ----------

def _por_grupo(precos: Iterable[licitacon.PrecoHomologado], texto) -> dict[tuple, list[tuple]]:
    grupos = defaultdict(list)
    for preco in precos:
        grupos[texto(preco.descricao), preco.unidade].append((preco.licitacao, preco.preco))
    return grupos


def descrever_grupos(grupos: dict[tuple, list[tuple]]) -> dict:
    """Quantos grupos têm o mínimo da regra da medição 22, quantos passam e quantos preços cabem neles."""
    total = sum(map(len, grupos.values()))
    com_minimo = [variacao for pares in grupos.values() if len(pares) >= servicos.MINIMO_PARA_REGRA
                  if servicos.tem_o_minimo(variacao := servicos.medir_variacao(pares))]
    passam = [variacao for variacao in com_minimo if servicos.motivo_do_grupo(variacao) is None]
    return {
        "grupos": len(grupos), "grupos_de_um_preco_so": sum(1 for pares in grupos.values() if len(pares) == 1),
        "com_20_precos_de_10_licitacoes": len(com_minimo), "passam_na_regra": len(passam),
        "parcela_que_passa": proporcao(len(passam), len(com_minimo)),
        "precos_nos_que_passam": sum(variacao.precos for variacao in passam),
        "parcela_dos_precos": proporcao(sum(variacao.precos for variacao in passam), total),
        "entre_precos": quartis([variacao.entre_precos for variacao in com_minimo], 2),
        "entre_licitacoes": quartis([variacao.entre_compras for variacao in com_minimo], 2)}


def mais_repetidas(grupos: dict[tuple, list[tuple]], quantas: int = 10) -> list[dict]:
    """As descrições com mais preços, entre as que aparecem em dez licitações ou mais: um texto assim não é nome de ninguém."""
    comuns = [(chave, pares) for chave, pares in grupos.items() if len({licitacao for licitacao, _ in pares}) >= servicos.MINIMO_DE_COMPRAS]
    comuns.sort(key=lambda par: (-len(par[1]), par[0]))
    return [{"descricao": texto, "unidade": unidade, "precos": len(pares), "orgaos": len({licitacao.orgao for licitacao, _ in pares}),
             "mediana": round((variacao := servicos.medir_variacao(pares)).mediana, 2), "passa_na_regra": servicos.motivo_do_grupo(variacao) is None}
            for (texto, unidade), pares in comuns[:quantas]]


def conferir_com_a_anp(precos: list[licitacon.PrecoHomologado], serie: ref.SerieDaAnp) -> dict:
    """O preço do litro contra a mediana da bomba no Rio Grande do Sul, no mês da homologação. Serve para ver se o campo é mesmo preço unitário."""
    resumos, saida = {(resumo.mes, resumo.produto): resumo.mediana for resumo in serie.resumos.values() if resumo.uf == "RS"}, {}
    for descricao, produto in COMBUSTIVEIS.items():
        do_produto = [preco for preco in precos if normalizar_unidade(preco.descricao) == descricao and preco.unidade == "L"]
        razoes = [preco.preco / resumos[preco.data[:7], produto] for preco in do_produto if preco.data and (preco.data[:7], produto) in resumos]
        saida[descricao] = {"precos": len(do_produto), "comparados": len(razoes), "razao": quartis(razoes, 3),
                            "a_ate_20_por_cento": proporcao(sum(0.8 <= razao <= 1.2 for razao in razoes), len(razoes))}
    return saida


def descrever_classes(precos: list[licitacon.PrecoHomologado], modelo: classificar.Modelo) -> dict:
    """Para quantas descrições o modelo da medição 19 infere a classe. O acerto dele foi medido em outros textos, não nestes."""
    amostra = gerador(SEMENTE, "medição 23", "descrições").sample(precos, min(TAMANHO_DA_AMOSTRA, len(precos)))
    resultados = [modelo.classificar(preco.descricao) for preco in amostra]
    com_classe = [resultado for resultado in resultados if resultado.classe is not None]
    return {"amostra": len(amostra), "com_classe": len(com_classe), "parcela": proporcao(len(com_classe), len(amostra)),
            "por_metodo": _em_ordem(Counter(resultado.metodo for resultado in com_classe)),
            "classes_distintas": len({resultado.classe for resultado in com_classe})}


def descrever_catalogo(resposta: dict) -> dict:
    conjuntos = resposta["result"]["results"]
    do_ano = next(conjunto for conjunto in conjuntos if conjunto["name"] == RS_CONJUNTO)
    recurso, = do_ano["resources"]
    if recurso["url"] != ARQUIVOS["tce_rs/licitacoes_2026.csv.zip"]:
        raise MedicaoParada("O catálogo do TCE-RS aponta para outro arquivo")
    return {"conjuntos_de_licitacoes": resposta["result"]["count"], 
            "por_ano": sum(1 for conjunto in conjuntos if re.fullmatch(r"licitacoes-consolidado-\d{4}", conjunto["name"])),
            "formato": recurso["format"], "atualizado_em": do_ano["metadata_modified"][:10],
            "licenca_no_catalogo": {"conjuntos_lidos": len(conjuntos), "com_licenca": sum(1 for conjunto in conjuntos if conjunto["license_id"])}}


def descrever_tabelas(pacote: zipfile.ZipFile, pessoas: Pessoas) -> dict:
    """Órgãos, objetos, modalidades, publicação no PNCP e quem aparece com documento e nome, em contagens."""
    onde = licitacon._POSICAO[licitacon.LICITACAO]
    por_objeto, por_modalidade, orgaos, licitacoes = Counter(), Counter(), defaultdict(int), 0
    for _, linha in licitacon.linhas(pacote, licitacon.LICITACAO):
        licitacoes += 1
        por_objeto[linha[onde["TP_OBJETO"]]] += 1
        por_modalidade[linha[onde["CD_TIPO_MODALIDADE"]]] += 1
        orgaos[linha[onde["CD_ORGAO"]], linha[onde["NM_ORGAO"]].split(" ")[0]] += 1

    vencedores, com_familia, itens, longa = Counter(), 0, 0, 0
    posicao = licitacon._POSICAO[licitacon.ITEM]
    for _, linha in licitacon.linhas(pacote, licitacon.ITEM):
        itens += 1
        vencedores.update({linha[coluna] for coluna in licitacon._TIPO_DO_DOCUMENTO[licitacon.ITEM] if linha[coluna]})
        com_familia += bool(linha[posicao["CD_TIPO_FAMILIA"]])
        longa += len(linha[posicao["DS_ITEM"]]) > 200

    de_pessoas, com_contato = Counter(), Counter()
    for linha in _tabela(pacote, "pessoas.csv"):
        forma = m16.forma_do_identificador(linha["NR_DOCUMENTO"])
        de_pessoas[forma] += 1
        if forma == m16.CPF:
            com_contato.update(campo for campo in ("NM_PESSOA", "LOGRADOURO", "TELEFONE", "DS_EMAIL") if linha[campo].strip())
        pessoas.anotar(linha["NR_DOCUMENTO"], linha["NM_PESSOA"])
    no_pncp = {tuple(linha[campo] for campo in ("CD_ORGAO", "NR_LICITACAO", "ANO_LICITACAO", "CD_TIPO_MODALIDADE"))
               for linha in _tabela(pacote, "evento_lic.csv") if linha["TP_VEICULO_PUBLICACAO"] == "P"}
    de_prefeitura = [quantas for (_, inicio), quantas in orgaos.items() if inicio == "PM"]
    return {
        "tabelas": {membro.filename: membro.file_size for membro in pacote.infolist()}, "colunas_do_item": list(licitacon.COLUNAS[licitacon.ITEM]),
        "licitacoes": licitacoes, "orgaos": len(orgaos), "prefeituras": len(de_prefeitura), "licitacoes_de_prefeituras": sum(de_prefeitura),
        "por_objeto": _em_ordem(por_objeto), "por_modalidade": _em_ordem(por_modalidade), "itens": itens,
        "itens_com_familia_do_leiaute": com_familia, "itens_com_descricao_de_mais_de_200_letras": longa,
        "itens_por_tipo_de_documento": _em_ordem(vencedores),
        "licitacoes_com_publicacao_no_pncp": len(no_pncp), "parcela_no_pncp": proporcao(len(no_pncp), licitacoes),
        "pessoas_por_forma_do_documento": _em_ordem(de_pessoas), "cpf_com_dado_de_contato": _em_ordem(com_contato)}


def _tabela(pacote: zipfile.ZipFile, nome: str) -> Iterator[dict]:
    """Uma tabela que o leitor não abre, com os mesmos limites de tamanho. Nela nenhum nome de coluna se repete."""
    licitacon.conferir_membro(pacote, nome)
    try:
        with pacote.open(nome) as bruto, io.TextIOWrapper(bruto, encoding="utf-8-sig", newline="") as texto:
            leitor = licitacon.com_teto(texto, nome)
            _, colunas = next(leitor, (0, []))
            for _, campos in leitor:
                if campos:
                    yield dict(zip(colunas, campos))
    except (UnicodeDecodeError, csv.Error):
        raise MedicaoParada(f"{nome}: não é um CSV em UTF-8") from None


def medir_tce_rs(caminho: Path, catalogo: dict, pessoas: Pessoas) -> dict:
    contagem, inicio = Counter(), time.perf_counter()
    precos = list(licitacon.ler_precos(caminho, contagem))
    segundos = round(time.perf_counter() - inicio)
    if len(precos) != contagem[licitacon.ACEITOS] or contagem[licitacon.ITENS] != len(precos) + sum(contagem[motivo] for motivo in licitacon.MOTIVOS):
        raise MedicaoParada("Os itens lidos não são os aceitos mais os que ficaram de fora")
    with licitacon.abrir(caminho) as pacote:
        tabelas = descrever_tabelas(pacote, pessoas)
    iguais = _por_grupo(precos, normalizar_unidade)
    mesmas_palavras = _por_grupo(precos, lambda texto: tuple(sorted(set(classificar.normalizar(texto)))))
    return {
        "catalogo": descrever_catalogo(catalogo), "bytes_do_zip": caminho.stat().st_size, "arquivo": tabelas,
        "leitura_do_modulo": {
            "segundos": segundos, "contagem": {nome: contagem[nome] for nome in (licitacon.ITENS, licitacon.ACEITOS, *licitacon.MOTIVOS)},
            "orgaos": len({preco.licitacao.orgao for preco in precos}), "licitacoes": len({preco.licitacao for preco in precos}),
            "por_modalidade": _em_ordem(Counter(preco.licitacao.modalidade for preco in precos)),
            "por_mes_da_homologacao": dict(sorted(Counter(preco.data[:7] if preco.data else "sem data" for preco in precos).items())),
            "por_unidade": _em_ordem(Counter(preco.unidade for preco in precos), 15),
            "quantidade_1_ou_menos": proporcao(sum(preco.quantidade <= 1 for preco in precos), len(precos)),
            "letras_da_descricao": quartis([len(preco.descricao) for preco in precos], 0)},
        "comparacao": {"texto_e_unidade_iguais": descrever_grupos(iguais), "mesmas_palavras_e_unidade": descrever_grupos(mesmas_palavras),
                       "descricoes_mais_repetidas": mais_repetidas(iguais),
                       "combustivel_contra_a_anp": conferir_com_a_anp(precos, ref.carregar_anp(ANP))},
        "classe_inferida": descrever_classes(precos, classificar.carregar(MODELO))}


# ---------- TCU ----------

def do_tcu_no_ceis(caminho: Path) -> dict:
    """As sanções do TCU que o CEIS do dia já traz, por tipo de sanção e de pessoa. Só contagens."""
    por_tipo = Counter()
    with sancoes.abrir(caminho) as (cadastro, referencia, linhas):
        onde = {coluna: posicao for posicao, coluna in enumerate(sancoes.CABECALHO[cadastro])}
        for linha in linhas:
            if sem_acentos(linha[onde["ÓRGÃO SANCIONADOR"]]).upper().strip() == "TRIBUNAL DE CONTAS DA UNIAO":
                tipo = linha[onde["CATEGORIA DA SANÇÃO"]]
                pessoa = linha[onde["TIPO DE PESSOA"]] or "vazio"
                por_tipo[f'{tipo if tipo in sancoes.TIPOS_DE_SANCAO else "fora da lista conhecida"}, tipo de pessoa {pessoa}'] += 1
    return {"arquivo_de": referencia, "linhas": sum(por_tipo.values()), "por_tipo_de_sancao_e_de_pessoa": _em_ordem(por_tipo)}


def descrever_tcu(paginas: dict[str, str], acordaos: list[dict], recusa: dict, ceis: Path) -> dict:
    # Só as duas listas de sanção: a de inabilitados e a de inidôneos.
    documentados = sorted(set(re.findall(r"(GET|POST)\s+https://certidoes\.apps\.tcu\.gov\.br/api/publico/(responsaveis-in[a-z]+)",
                                         texto_visivel(paginas["webservices"]))))
    return {
        "metodo_documentado_por_lista": {lista: metodo for metodo, lista in documentados},
        "lista_de_inidoneos_por_get": recusa.get("status"),
        "listas_trazem_cpf": _tem(r"tipoRegistro.{0,30}CPF", paginas["webservices"]),
        "termos": {"direitos_reservados": _tem(r"direitos autorais e de propriedade intelectual reservados", paginas["termos"]),
                   "permite_republicar_citando_a_fonte": _tem(r"republica[çc][ãa]o e divulga[çc][ãa]o de conte[úu]dos p[úu]blicos s[ãa]o permitidas",
                                                              paginas["termos"]),
                   "proibe_uso_comercial": _tem(r"S[ãa]o proibidas reprodu[çc][õo]es.{0,160}fins comerciais", paginas["termos"])},
        "acordaos_por_get": {"registros_pedidos": 5, "registros_devolvidos": len(acordaos),
                             "campos": sorted({campo for acordao in acordaos for campo in acordao})},
        "ja_no_ceis": do_tcu_no_ceis(ceis)}


# ---------- Querido Diário ----------

def descrever_querido_diario(respostas: dict[str, dict], documentacao: str, tempos: dict[str, float]) -> dict:
    cidades, busca = respostas["cidades"]["cities"], respostas["busca de dezembro"]
    diarios = busca["gazettes"]
    return {
        "endereco": QD, "cidades": len(cidades), "parcela_dos_municipios": proporcao(len(cidades), MUNICIPIOS_DO_BRASIL),
        "cidades_por_uf": _em_ordem(Counter(cidade["state_code"] for cidade in cidades)),
        "campos_do_diario": sorted({campo for diario in diarios for campo in diario}),
        "formato_do_original": _em_ordem(Counter(diario["url"].rsplit(".", 1)[-1].lower() for diario in diarios)),
        "diarios_com_a_palavra_licitacao_desde_01_12_2026": busca["total_gazettes"],
        "total_sem_data": respostas["busca sem data"]["total_gazettes"], "segundos_por_consulta": tempos,
        "licenca_do_conteudo": "CC-BY 4.0" if _tem(r"Creative Commons Attribution 4\.0", documentacao) else "não achada"}


# ---------- medição ----------

def pedidos_desta_medicao(coletor: Coletor, usados: set[str]) -> dict:
    """Pedidos de rede por domínio aos endereços desta medição, com os de EXPLORACAO e as novas tentativas. Conta tudo até esta execução."""
    linhas = [json.loads(linha) for linha in (coletor.pasta / "_registro.jsonl").read_text(encoding="utf-8").splitlines()]
    def explorado(endereco: str) -> bool:
        return endereco not in usados and (endereco in EXPLORACAO or endereco.startswith(TCU_DADOS_ABERTOS))

    da_medicao = [linha for linha in linhas if linha["url"] in usados or explorado(linha["url"])]
    if faltam := usados - {linha["url"] for linha in da_medicao}:
        raise MedicaoParada(f"O registro de chamadas não tem {len(faltam)} pedidos desta medição: rode o passo baixar")
    por_dominio = defaultdict(Counter)
    for linha in da_medicao:
        por_dominio[linha["dominio"]][str(linha["status"])] += 1
    return {"total": len(da_medicao), "de_exploracao": sum(1 for linha in da_medicao if explorado(linha["url"])),
            "por_dominio_e_status": {dominio: dict(sorted(status.items())) for dominio, status in sorted(por_dominio.items())}}


def medir(pasta: Path) -> None:
    manifesto = ref.ler_manifesto(pasta)
    if not all(ref.integro(pasta, nome, manifesto) for nome in ARQUIVOS):
        raise MedicaoParada("Falta um arquivo, ou ele não bate com o manifesto: rode o passo baixar")
    ceis = max(CEIS.glob("*_CEIS.zip"), default=None)
    if ceis is None or not MODELO.is_file() or not ANP.is_file():
        raise MedicaoParada("Faltam em dados/ o CEIS da medição 21, o modelo da medição 19 ou o resumo da ANP")
    m, pessoas = m16.medicao_sem_rede(), Pessoas()
    paginas = _das_paginas(m)
    enderecos = {*m.urls, *ARQUIVOS.values(), TCU_INIDONEOS}
    ultimas = chamadas(m.coletor, enderecos)
    conteudo = {
        "tipo": "arquivos inteiros de um período e amostras pequenas das APIs; nenhuma conta vale para fora do período lido",
        "pedidos_de_rede": pedidos_desta_medicao(m.coletor, enderecos),
        "arquivos": {nome: {campo: manifesto[nome][campo] for campo in ("url", "bytes", "sha256", "coletado_em", "segundos")} for nome in ARQUIVOS},
        "tce_sp": {
            "despesas_pela_api": descrever_despesas(paginas["despesas"], pessoas),
            "licitacoes": descrever_licitacoes(pasta / "tce_sp/licitacao-2025-12.zip", pessoas),
            "ajustes": descrever_ajustes(pasta / "tce_sp/ajustes-2025-2o-semestre.zip", pessoas),
            "licenca_nas_paginas": any(_tem(r"licen[çc]a (?:aberta|de uso|creative)|creative commons", pagina) for pagina in paginas["sp"].values())},
        "tce_rs": medir_tce_rs(pasta / "tce_rs/licitacoes_2026.csv.zip", paginas["rs"], pessoas),
        "tcu": descrever_tcu(paginas["tcu"], paginas["acordaos"], ultimas.get(TCU_INIDONEOS, {}), ceis),
        "querido_diario": descrever_querido_diario(paginas["qd"], paginas["documentacao_qd"],
                                                   {nome: ultimas[endereco]["segundos"] for nome, endereco in QD_CONSULTAS.items()}),
        "ressalvas": [
            "Os dados dos dois tribunais estaduais são declarados pelos órgãos e não são conferidos pelo tribunal, segundo as páginas deles.",
            "O preço do TCE-RS é o da proposta vencedora, não o de uma nota fiscal.",
            "Texto igual na descrição não garante produto igual: marca, tamanho e embalagem podem estar só no edital.",
            "O TCE-RS não declara licença no catálogo, e o TCE-SP não cita nenhuma nas páginas lidas.",
            "Uma licitação do TCE-RS pode estar também no PNCP ou no Compras.gov.br, e o arquivo não traz a chave delas.",
            "Os POST documentados pelo TCU não foram feitos."]}
    pessoas.conferir(json.dumps(conteudo, ensure_ascii=False))
    gravar("m23_tribunais_e_controle", __doc__.splitlines()[0], m, conteudo)


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m investigacao.m23_tribunais_e_controle", description=__doc__.splitlines()[0])
    leitor.add_argument("passo", choices=("baixar", "medir"))
    leitor.add_argument("--pasta", type=Path, default=PASTA, help="pasta dos arquivos (padrão: dados/tribunais)")
    opcoes = leitor.parse_args(argumentos)
    try:
        {"baixar": baixar, "medir": medir}[opcoes.passo](opcoes.pasta)
    except (MedicaoParada, m16.MedicaoInterrompida, ref.ReferenciaInvalida, ref.FonteNaoEntregou, licitacon.LicitaconInvalido,
            sancoes.SancaoInvalida, classificar.ModeloInvalido) as erro:
        print(erro, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
