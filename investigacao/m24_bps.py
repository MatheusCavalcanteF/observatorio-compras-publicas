"""Medição 24: Banco de Preços em Saúde (BPS), do Ministério da Saúde, e o que dá para comparar com o Compras.gov.br e a CMED.

Dois passos:

    python -m investigacao.m24_bps baixar   # rede: páginas do gov.br, o portal de dados abertos do SUS e o servidor de arquivos dele
    python -m investigacao.m24_bps medir    # sem rede, cerca de dois minutos

Só GET e só HTTPS, sem credencial. Os arquivos ficam em `dados/bps/`, fora do Git, com um manifesto, e a página do portal, no cache. O que já está
neles não é pedido de novo. Compras.gov.br, PNCP e Receita: nenhum pedido.

De onde vêm os arquivos
-----------------------
A página das bases anuais, no gov.br, lista uma base por ano desde 1997. As três mais novas são duas planilhas, publicadas em 2023 e em fevereiro de
2025. A página de dados abertos do mesmo ministério leva ao portal de dados abertos do SUS, que tem um CSV por ano, de 2020 em diante, refeito
todo dia. A medição usa os CSV e confere quanto das planilhas está neles.

O portal guarda os arquivos num servidor compartilhado (`s3.sa-east-1.amazonaws.com`). O catálogo de fontes só aceita a pasta do BPS nele, e os
endereços saem da página do portal, não de um padrão.

O que é comparado
-----------------
- Catálogo: o código e o padrão descritivo (PDM) contra o que está no cache das medições 2, 3, 5 e 6.
- CMED: o registro da Anvisa contra o da lista de preços máximos de `dados/referencias/`, da medição 20.
- Compras.gov.br: compradores que também estão no cadastro de unidades, compras que aparecem nas duas fontes e a mediana do mesmo código na
  mesma unidade. Os registros do cache não são amostra aleatória.
- Variação: a regra da medição 22, a mesma dos materiais e do TCE-RS.

O resultado traz contagens, proporções, nomes de colunas e descrições do catálogo. O arquivo tem nome de fornecedor e, na observação de compras
judiciais, às vezes o do paciente: desse campo só saem contagens. O passo `medir` para antes de gravar se achar no texto o nome ou o
documento de alguém dos arquivos lidos.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import zipfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple

from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao.coleta import Coletor
from investigacao.comum import PASTA_DADOS, UASG, Medicao, baixar_pdms, gravar, proporcao
from investigacao.documento import cnpj_valido, normalizar_documento
from investigacao.estatistica import arredondar, razao_finita
from investigacao.m02_cadastro_orgaos import baixar_tudo
from investigacao.m05_precos import PRECO_UNITARIO, capacidade_por_extenso, classe_do_criterio
from investigacao.m20_referencias import codigos_do_cache, palavras, quartis
from investigacao.m23_tribunais_e_controle import MUNICIPIOS_DO_BRASIL, MedicaoParada, Pessoas, _em_ordem, _tem, descrever_grupos, texto_visivel
from investigacao.privacidade import classificar_fornecedor
from investigacao.texto import normalizar_unidade
from observatorio import bps, servicos
from observatorio import referencias as ref

PASTA = PASTA_DADOS / "bps"
REFERENCIAS = PASTA_DADOS / "referencias"

BPS = ref.GOV + "/saude/pt-br/acesso-a-informacao/banco-de-precos"
BASES = BPS + "/bases-anuais-compiladas"
PAGINAS = {
    "paginas/bps.html": BPS,
    "paginas/bases.html": BASES,
    "paginas/bases_2.html": BASES + "?b_start:int=15",
    "paginas/arquivo_2023_2024.html": BASES + "/registro-de-compras-compilados-ano-base-2023-2024/view",
    "paginas/dados_abertos.html": ref.GOV + "/saude/pt-br/acesso-a-informacao/dados-abertos"}
PLANILHAS = {
    "bases/2023-2024.xlsx": BASES + "/registro-de-compras-compilados-ano-base-2023-2024/@@download/file",
    "bases/2022.xlsx": BASES + "/registro-de-compras-compilado-ano-base-2022/@@download/file"}
DOCUMENTOS = {
    "documentos/informe_2023_2024.pdf": BPS + "/informe-dados-de-2023-a-2024",
    "documentos/dicionario_do_painel.pdf": BPS + "/publicacoes/dicionario-de-dados-painel-de-precos/@@download/file"}

PORTAL = "https://dadosabertos.saude.gov.br"
CONJUNTO = PORTAL + "/dataset/bps"
ARQUIVOS_DO_PORTAL = "https://s3.sa-east-1.amazonaws.com/ckan.saude.gov.br/BPS/"
METADADOS = "documentos/metadados.pdf"

# Pedidos feitos à mão até achar os endereços acima, com os redirecionamentos. `baixar` não os repete, mas eles contam no total.
DESDE = "2026-12-25"  # a medição 10 já tinha pedido a página das bases, em novembro
EXPLORACAO = (BPS + "/faq", BPS + "/perguntas-frequentes/faq", BPS + "/painel", ref.GOV + "/pncp/pt-br/outras-funcionalidades/banco-de-precos-em-saude")

LICENCA = r"Creative Commons Atribui[çc][ãa]o-SemDeriva[çc][õo]es 3\.0"
RECENTES = 2       # quantos dos últimos anos entram na variação e nas descrições mais comuns
COMPARAVEIS = 3    # e na comparação de medianas com o Compras.gov.br
MINIMO_DE_CADA_LADO = 5
ALIQUOTAS = ("0%", "23%")  # a menor e a maior da lista da CMED: o arquivo não diz a do comprador
SOLIDOS = {"COMPRIMIDO": ref.COMPRIMIDO, "CAPSULA": ref.CAPSULA, "DRAGEA": ref.DRAGEA}

# O que na observação indica uma pessoa atendida. Só serve para contar.
_PACIENTE = re.compile(r"\b(?:(?:pacientes?|requerentes?|benefici[aá]ri[oa]s?|em favor d[aeo])\b|autora?\s*:)", re.I)
_INICIAIS = re.compile(r"[\s:;,(-]*(?:[A-ZÀ-Þ]\.\s?){2,}")  # logo depois da palavra: "paciente X. Y. Z."


# ---------- páginas ----------

def bases_na_pagina(pagina: str) -> list[dict]:
    """As bases anuais da página do gov.br, com a data em que cada uma foi publicada."""
    achados = re.findall(r"Registro de Compras Compilados? - Ano Base ([0-9]{4}(?:-[0-9]{4})?) Bases anuais compiladas do Ministério da Saúde\. "
                         r"publicado ([0-9]{2})/([0-9]{2})/([0-9]{4})", texto_visivel(pagina))
    return [{"ano_base": anos, "publicada_em": f"{ano}-{mes}-{dia}"} for anos, dia, mes, ano in achados]


def ler_conjunto(pagina: str) -> dict:
    """Os metadados do conjunto, que a página do portal traz em JSON."""
    achado = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', pagina, re.S)
    conjunto = json.loads(achado[1])["props"]["pageProps"] if achado else {}
    if conjunto.get("name") != "bps" or not conjunto.get("resources"):
        raise MedicaoParada("A página do portal não traz o conjunto do BPS")
    return conjunto


def arquivos_do_portal(conjunto: dict) -> dict[str, str]:
    """Nome local e endereço do CSV de cada ano e do dicionário. Endereço fora da pasta do BPS para a medição."""
    saida = {}
    for recurso in conjunto["resources"]:
        endereco = recurso["url"].strip()
        if recurso["format"] == "PDF":
            saida[METADADOS] = endereco
        elif recurso["format"] == "CSV":
            saida[f"bases/{ref.nome_do_arquivo(endereco)}"] = endereco
    if not all(endereco.startswith(ARQUIVOS_DO_PORTAL) for endereco in saida.values()):
        raise MedicaoParada("O portal aponta para um arquivo fora da pasta do BPS")
    bases = saida.keys() - {METADADOS}
    if METADADOS not in saida or not bases or not all(re.fullmatch(r"bases/20[0-9]{2}_csv\.zip", nome) for nome in bases):
        raise MedicaoParada("Os arquivos do portal não são os esperados: um CSV por ano e o dicionário")
    return dict(sorted(saida.items()))


def _pagina_do_conjunto(m: Medicao) -> str:
    resposta = m.obter(CONJUNTO)
    if resposta.status != 200:
        raise MedicaoParada(f"Resposta {resposta.status} em {CONJUNTO}")
    return resposta.texto()


def baixar(pasta: Path, coletor: Coletor | None = None) -> None:
    m, manifesto = Medicao(coletor), ref.ler_manifesto(pasta)
    for nome, endereco in {**PAGINAS, **DOCUMENTOS, **PLANILHAS, **arquivos_do_portal(ler_conjunto(_pagina_do_conjunto(m)))}.items():
        ref.trazer(pasta, nome, endereco, m.coletor, manifesto)
    print(f"{len(manifesto)} arquivos em {pasta}", file=sys.stderr)


def _licenca(pagina: str) -> str:
    return "CC BY-ND 3.0" if _tem(LICENCA, pagina) else "não achada"


def descrever_origem(paginas: dict[str, str], pagina_do_conjunto: str) -> dict:
    conjunto = ler_conjunto(pagina_do_conjunto)
    bases = [*bases_na_pagina(paginas["paginas/bases.html"]), *bases_na_pagina(paginas["paginas/bases_2.html"])]
    frequencia = {extra["key"].strip(" :"): extra["value"] for extra in conjunto["extras"]}
    return {
        "pagina_das_bases": {
            "bases": len(bases), "primeiro_ano": bases[-1]["ano_base"], "mais_novas": bases[:2],
            "diz_que_o_formato_e_csv": _tem(r"em formato CSV", paginas["paginas/bases.html"]),
            "arquivo_mais_novo_e_xlsx": _tem(r"\.xlsx", paginas["paginas/arquivo_2023_2024.html"]),
            "aponta_para_o_portal": PORTAL.split("//")[1] in paginas["paginas/bases.html"],
            "licenca_no_rodape": _licenca(paginas["paginas/bases.html"])},
        "bps_aceita_compra_privada": _tem(r"compras p[úu]blicas e privadas", paginas["paginas/bps.html"]),
        "portal": {
            "achado_pela_pagina_de_dados_abertos": PORTAL.split("//")[1] in paginas["paginas/dados_abertos.html"],
            "recursos_por_formato": _em_ordem(Counter(recurso["format"] for recurso in conjunto["resources"])),
            "atualizado_em": conjunto["metadata_modified"][:10], "frequencia_declarada": frequencia.get("Frequência de atualização"),
            "licenca_no_campo_do_conjunto": conjunto["license_id"] or "vazio", "licenca_no_rodape": _licenca(pagina_do_conjunto)}}


# ---------- arquivos inteiros ----------

class Linha(NamedTuple):
    """O que se usa de um registro da fonte, com documentos. Fica só na memória."""
    ano: int
    comprador: str
    fornecedor: str
    codigo: int
    pdm: int | None
    preco: float
    quantidade: int
    dia: date
    inserido_em: date | None
    uf: str
    judicial: bool


class Contas:
    """As contagens de um ano, sobre todas as linhas, inclusive as que o leitor deixa de fora."""

    def __init__(self):
        self.linhas, self.vazias, self.contagem = 0, Counter(), Counter()
        self.por = defaultdict(Counter)
        self.distintos = defaultdict(set)
        self.atrasos: list[int] = []


def ler_brutos(caminhos: dict[int, Path], pessoas: Pessoas) -> tuple[list[Linha], dict[int, Contas], dict[int, tuple[str, str]]]:
    """As linhas, as contagens por ano e a descrição e o PDM de cada código. Nome e documento só vão para `pessoas`.

    Os números e as datas são conferidos também nas linhas que `bps.ler_precos` deixa de fora antes de ler, como as judiciais. O erro diz a
    linha e o campo, nunca o conteúdo.
    """
    saida, contas, codigos, nomes = [], {}, {}, set()
    for ano, caminho in caminhos.items():
        conta = contas[ano] = Contas()
        for onde, campos in bps.linhas(caminho):
            linha = bps._Leitor(onde, campos)
            c = dict(zip(bps.COLUNAS, campos))
            c |= {coluna: normalizar_documento(c[coluna]) for coluna in ("cnpj_instituicao", "cnpj_fornecedor", "cnpj_fabricante")}
            conta.linhas += 1
            conta.vazias.update(coluna for coluna, valor in c.items() if not valor.strip())
            for coluna in ("sg_uf", "ds_esfera", "modalidade", "tp_compra"):
                conta.por[coluna][c[coluna]] += 1
            conta.distintos["municipios"].add((c["sg_uf"], c["no_municipio"]))
            conta.distintos["compradores"].add(c["cnpj_instituicao"])
            # Como no leitor: sem o número do processo, cada registro conta como uma compra.
            processo = " ".join(c["nu_processo_compra"].split()) or f'registro {c["co_seq_bps"]}'
            conta.distintos["compras"].add((c["cnpj_instituicao"], processo))
            conta.distintos["codigos"].add(c["co_catmat"])
            compra = date.fromisoformat(linha.dia("dt_compra"))
            insercao = date.fromisoformat(linha.dia("dt_insercao")) if linha.texto("dt_insercao") else None
            if insercao:
                conta.atrasos.append((insercao - compra).days)
                conta.contagem["ultima_insercao"] = max(conta.contagem["ultima_insercao"], insercao.toordinal())
            contar_pessoas(c, conta.contagem)
            nomes |= {(c["cnpj_fornecedor"], c["no_fornecedor"]), (c["cnpj_fabricante"], c["no_fabricante"]), (c["cnpj_instituicao"], "")}
            codigo, pdm = int(linha.casar("co_catmat", bps._CATMAT, "um código de material")), linha.texto("co_pdm")
            # Fica o primeiro valor preenchido de cada campo: uma linha pode vir sem o PDM que outra do mesmo código traz.
            do_codigo = c["ds_item"].strip(), pdm, c["no_pdm"].strip()
            codigos[codigo] = tuple(antes or agora for antes, agora in zip(codigos.get(codigo, do_codigo), do_codigo))
            saida.append(Linha(ano, sys.intern(c["cnpj_instituicao"]), sys.intern(c["cnpj_fornecedor"]), codigo,
                               linha.inteiro("co_pdm") if pdm else None, linha.decimal("vl_preco_unitario"), linha.inteiro("qt_medicamento"),
                               compra, insercao, sys.intern(c["sg_uf"]), c["tp_compra"] == bps.JUDICIAL))
    for documento, nome in nomes:
        pessoas.anotar(documento, nome)
    return saida, contas, codigos


def contar_pessoas(c: dict[str, str], contagem: Counter) -> None:
    """Onde há dado de pessoa física, em contagens."""
    observacao, judicial = c["ds_observacao"], c["tp_compra"] == bps.JUDICIAL
    contagem["compras_judiciais"] += judicial
    contagem["judiciais_com_observacao"] += judicial and bool(observacao.strip())
    contagem["observacao_que_cita_paciente_em_compra_judicial"] += judicial and bool(_PACIENTE.search(observacao))
    contagem["observacao_que_cita_paciente_nas_outras"] += not judicial and bool(_PACIENTE.search(observacao))
    contagem["observacao_com_iniciais_logo_depois_de_citar_o_paciente"] += any(
        _INICIAIS.match(observacao, achado.end()) is not None for achado in _PACIENTE.finditer(observacao))
    contagem["observacao_com_numero_no_formato_de_cpf"] += bool(bps._CPF.search(observacao))
    contagem["descricao_com_numero_no_formato_de_cpf"] += bool(bps._CPF.search(c["ds_item"]))
    contagem["razao_social_do_fornecedor_com_11_digitos"] += bool(bps._CPF.search(c["no_fornecedor"]))
    contagem["razao_social_do_fabricante_com_11_digitos"] += bool(bps._CPF.search(c["no_fabricante"]))
    contagem["fornecedor_com_documento_que_nao_e_cnpj_valido"] += not cnpj_valido(c["cnpj_fornecedor"])
    contagem["fabricante_com_documento_que_nao_e_cnpj_valido"] += not cnpj_valido(c["cnpj_fabricante"])
    contagem[f'fornecedor, {classificar_fornecedor(c["cnpj_fornecedor"], c["no_fornecedor"])}'] += 1


def descrever_ano(conta: Contas) -> dict:
    distintos = {nome: len(valores) for nome, valores in conta.distintos.items()}
    ultima = conta.contagem["ultima_insercao"]
    return {
        "registros": conta.linhas, **distintos, "parcela_dos_municipios": proporcao(distintos["municipios"], MUNICIPIOS_DO_BRASIL),
        "por_esfera": _em_ordem(conta.por["ds_esfera"]), "por_uf": _em_ordem(conta.por["sg_uf"]),
        "por_modalidade": _em_ordem(conta.por["modalidade"]), "dias_da_compra_ao_registro": quartis(conta.atrasos, 0),
        "ultima_insercao": date.fromordinal(ultima).isoformat() if ultima else None}


def descrever_pessoas(contas: Iterable[Contas]) -> dict:
    soma = Counter()
    for conta in contas:
        soma.update({nome: valor for nome, valor in conta.contagem.items() if nome != "ultima_insercao"})
    por_classe = Counter({nome.removeprefix("fornecedor, "): valor for nome, valor in soma.items() if nome.startswith("fornecedor, ")})
    return {**{nome: valor for nome, valor in soma.items() if not nome.startswith("fornecedor, ")},
            "registros_por_classe_do_fornecedor_so_pelo_documento_e_pelo_nome": _em_ordem(por_classe)}


def descrever_arquivos(pasta: Path, caminhos: dict[int, Path]) -> dict:
    tamanhos = {}
    for ano, caminho in caminhos.items():
        with zipfile.ZipFile(caminho) as pacote:
            tamanhos[str(ano)] = {"bytes_do_zip": caminho.stat().st_size, "bytes_do_csv": pacote.infolist()[0].file_size}
    return {"formato": "CSV dentro de um zip", "separador": ";", "codificacao": "UTF-8", "decimal": "ponto", "data": "DD/MM/AAAA",
            "colunas": list(bps.COLUNAS), "por_ano": tamanhos}


# ---------- planilhas da página do gov.br ----------

def _da_celula(onde: str, campo: str, texto: str, converter: Callable):
    try:
        return converter(texto)
    except (ValueError, OverflowError):
        raise MedicaoParada(f"{onde}: {campo} não é um número válido") from None


def ler_planilha(caminho: Path) -> Iterator[tuple[int, tuple]]:
    """Ano e chave de cada linha: comprador, código, fornecedor, dia, quantidade e preço. O cabeçalho pode vir depois de um aviso."""
    campos = ("CNPJ Instituição", "Código BR", "CNPJ Fornecedor", "Compra", "Qtd Itens Comprados", "Preço Unitário")
    with ref.abrir_planilha(caminho) as planilha:
        for folha in planilha.folhas:
            letras = None
            for numero, celulas in planilha.linhas(folha):
                if letras is None:
                    titulos = {" ".join(texto.split()): letra for letra, texto in celulas.items()}
                    letras = [titulos[campo] for campo in campos] if set(campos) <= set(titulos) else None
                    continue
                comprador, codigo, fornecedor, dia, quantidade, preco = (celulas.get(letra, "") for letra in letras)
                onde = f"{caminho.name}, linha {numero}"
                compra = _da_celula(onde, "Compra", dia, lambda texto: date(1899, 12, 30) + timedelta(days=int(float(texto))))
                yield compra.year, (
                    normalizar_documento(comprador).zfill(14), _da_celula(onde, "Código BR", codigo.removeprefix("BR"), int),
                    normalizar_documento(fornecedor).zfill(14), compra,
                    _da_celula(onde, "Qtd Itens Comprados", quantidade, lambda texto: round(float(texto))),
                    _da_celula(onde, "Preço Unitário", preco, lambda texto: round(float(texto), 2)))
            if letras is None:
                raise MedicaoParada("Uma aba da planilha do BPS não tem as colunas esperadas")


def conferir_planilhas(caminhos: Iterable[Path], brutos: list[Linha]) -> dict:
    """Quantas linhas das planilhas se repetem nelas mesmas e quantas das distintas estão no CSV do mesmo ano."""
    nas_planilhas = defaultdict(Counter)
    for caminho in caminhos:
        for ano, chave in ler_planilha(caminho):
            nas_planilhas[ano][chave] += 1
    no_csv = defaultdict(Counter)
    for linha in brutos:
        if linha.ano in nas_planilhas:
            no_csv[linha.ano][(linha.comprador, linha.codigo, linha.fornecedor, linha.dia, linha.quantidade, round(linha.preco, 2))] += 1
    saida = {}
    for ano, chaves in sorted(nas_planilhas.items()):
        distintas, em_comum = len(chaves), len(chaves.keys() & no_csv[ano].keys())
        saida[str(ano)] = {
            "linhas_na_planilha": chaves.total(), "repetidas_na_planilha": chaves.total() - distintas,
            "parcela_repetida": proporcao(chaves.total() - distintas, chaves.total()), "linhas_no_csv": no_csv[ano].total(),
            "repetidas_no_csv": no_csv[ano].total() - len(no_csv[ano]), "distintas_nas_duas": em_comum,
            "parcela_das_distintas_da_planilha_no_csv": proporcao(em_comum, distintas),
            "distintas_so_no_csv": len(no_csv[ano]) - em_comum}
    return saida


# ---------- catálogo ----------

def _descricao(texto: str) -> str:
    return re.sub(r"\s*([,:])\s*", r"\1", normalizar_unidade(texto))


def comparar_catalogo(brutos: list[Linha], codigos: dict[int, tuple[str, str, str]], do_cache: dict[int, tuple[int, str, str]],
                      pdms: list[dict]) -> dict:
    no_catalogo = {pdm["codigoPdm"] for pdm in pdms}
    com_pdm = sum(linha.pdm in no_catalogo for linha in brutos)  # linha a linha: o código pode vir sem o PDM em algumas
    em_comum = set(codigos) & set(do_cache)
    return {
        "registros": len(brutos), "codigos_distintos": len(codigos),
        "registros_com_codigo_de_seis_algarismos": sum(100_000 <= linha.codigo <= 999_999 for linha in brutos),
        "registros_com_pdm_que_existe_no_catalogo": com_pdm, "parcela_com_pdm_no_catalogo": proporcao(com_pdm, len(brutos)),
        "codigos_ja_vistos_no_cache_do_compras_gov": len(em_comum),
        "registros_com_esses_codigos": sum(linha.codigo in em_comum for linha in brutos),
        "parcela_com_esses_codigos": proporcao(sum(linha.codigo in em_comum for linha in brutos), len(brutos)),
        "com_descricao_igual_nas_duas_fontes": sum(_descricao(codigos[codigo][0]) == _descricao(do_cache[codigo][2]) for codigo in em_comum)}


# ---------- CMED ----------

def comparar_com_a_cmed(precos: list[bps.PrecoEmSaude], codigos: dict[int, tuple[str, str, str]], lista: ref.ListaDaCmed) -> dict:
    """A ponte pelo registro da Anvisa, ano a ano, e o preço do último ano contra o limite por comprimido, cápsula ou drágea.

    O registro que a lista repete em mais de uma apresentação não diz qual foi comprada: conta como ambíguo e não é comparado.
    """
    por_registro = defaultdict(list)
    for apresentacao in lista.apresentacoes:
        if apresentacao.registro:
            por_registro[apresentacao.registro].append(apresentacao)
    ultimo = max(preco.data[:4] for preco in precos)
    por_ano, contas, razoes, extremas = defaultdict(Counter), Counter(), defaultdict(list), Counter()
    contas["com_registro_em_mais_de_uma_apresentacao"] = contas["sem_limite_positivo_em_toda_aliquota"] = 0
    for preco in precos:
        conta = por_ano[preco.data[:4]]
        conta["registros"] += 1
        if preco.registro_anvisa is None:
            continue
        conta["com_registro_da_anvisa"] += 1
        candidatas = por_registro.get(preco.registro_anvisa)
        if not candidatas:
            continue
        conta["na_lista_da_cmed"] += 1
        if preco.data[:4] != ultimo:
            continue
        contas["com_apresentacao_na_lista"] += 1
        if len(candidatas) > 1:
            contas["com_registro_em_mais_de_uma_apresentacao"] += 1
            continue
        item, = candidatas
        limites = {aliquota: ref.limite_para_o_governo(item, aliquota) for aliquota in ALIQUOTAS}
        contas["com_a_mesma_substancia_no_catalogo"] += bool(palavras(codigos[preco.codigo][2]) & palavras(" ".join(item.substancias)))
        conteudo, unidade = ref.unidades_na_embalagem(item.apresentacao), SOLIDOS.get(preco.unidade)
        if conteudo is None:
            contas["sem_quantidade_clara_na_embalagem"] += 1
        elif conteudo[0] != unidade or preco.capacidade is not None:
            contas["em_outra_unidade"] += 1
        elif item.regime == ref.LIBERADO:
            contas["sem_limite_por_ser_liberado"] += 1
        elif any(limite is None or limite[0] <= 0 for limite in limites.values()):
            contas["sem_limite_positivo_em_toda_aliquota"] += 1
        else:
            contas["comparados"] += 1
            for aliquota, (limite, _) in limites.items():
                razao = preco.preco / (limite / conteudo[1])
                razoes[aliquota].append(razao)
                extremas[aliquota] += razao >= 10
    return {
        "lista_publicada_em": lista.publicada_em.isoformat(), "por_ano": {ano: dict(conta) for ano, conta in sorted(por_ano.items())},
        "registros_da_anvisa_repetidos_na_lista": sum(len(candidatas) > 1 for candidatas in por_registro.values()), "ano_comparado": ultimo, **contas,
        "preco_sobre_o_limite": {f"ICMS {aliquota}": {"razao": quartis(valores, 3), "parcela_acima_de_1": proporcao(sum(razao > 1 for razao in valores), len(valores)),
                                                     "de_10_vezes_ou_mais": extremas[aliquota]} for aliquota, valores in razoes.items()}}


# ---------- Compras.gov.br ----------

def orgaos_do_compras(m: Medicao) -> dict[str, set[str]]:
    """Os CNPJs de cada unidade compradora do cadastro da medição 2: o dela, quando informado, e o do órgão."""
    unidades = baixar_tudo(m, UASG, {"statusUasg": "true"}) + baixar_tudo(m, UASG, {"statusUasg": "false"})
    saida = {}
    for unidade in unidades:
        documentos = {normalizar_documento(unidade[campo]).zfill(14) for campo in ("cnpjCpfUasg", "cnpjCpfOrgao")}
        saida[str(unidade["codigoUasg"]).strip().zfill(6)] = {documento for documento in documentos if cnpj_valido(documento)}
    return saida


def medir_repeticao(brutos: list[Linha], registros: list[dict], orgaos: dict[str, set[str]]) -> dict:
    """Quanto as duas fontes podem ter das mesmas compras: compradores em comum e registros do cache que aparecem no BPS."""
    no_compras = set().union(*orgaos.values())
    compradores, linhas, das_duas = defaultdict(set), Counter(), Counter()
    por_codigo, compras_do_comprador = defaultdict(list), set()
    for linha in brutos:
        compradores[linha.ano].add(linha.comprador)
        linhas[linha.ano] += 1
        das_duas[linha.ano] += linha.comprador in no_compras
        por_codigo[linha.codigo, linha.fornecedor].append(linha)
        compras_do_comprador.add((linha.comprador, linha.codigo))
    todos, codigos, contas = set().union(*compradores.values()), {linha.codigo for linha in brutos}, Counter()
    for registro in registros:
        codigo = registro["codigoItemCatalogo"]
        if codigo not in codigos:
            continue
        do_registro = orgaos.get(str(registro["codigoUasg"]).strip().zfill(6), set()) & todos
        iguais = [linha for linha in por_codigo[codigo, normalizar_documento(registro["niFornecedor"])]
                  if abs(linha.preco - registro["precoUnitario"]) <= 0.005]
        contas["registros_do_cache_com_codigo_que_esta_no_bps"] += 1
        contas["de_comprador_que_tambem_usa_o_bps"] += bool(do_registro)
        contas["desses_com_o_mesmo_codigo_comprado_no_bps"] += any((comprador, codigo) in compras_do_comprador for comprador in do_registro)
        contas["com_mesmo_codigo_fornecedor_e_preco_no_bps"] += bool(iguais)
        contas["e_a_mesma_quantidade"] += any(linha.quantidade == round(registro["quantidade"]) for linha in iguais)
        contas["e_o_mesmo_comprador"] += any(linha.comprador in do_registro for linha in iguais)
    return {
        "compradores_por_ano": {str(ano): {"no_bps": len(quem), "tambem_no_cadastro_do_compras_gov": len(quem & no_compras),
                                           "parcela_dos_registros_deles": proporcao(das_duas[ano], linhas[ano])}
                                for ano, quem in sorted(compradores.items())},
        "registros": dict(contas)}


def _por_extenso(embalagem: tuple) -> str:
    """("AMPOLA", 1.0, "ML") vira "AMPOLA 1 ML"."""
    return " ".join(capacidade_por_extenso(parte) if isinstance(parte, float) else parte for parte in embalagem if parte)


def _embalagem(registro: dict) -> tuple:
    """A unidade do Compras.gov.br na forma do BPS. A fonte põe zero quando não há capacidade."""
    capacidade = float(registro["capacidadeUnidadeFornecimento"] or 0) or None
    return normalizar_unidade(registro["nomeUnidadeFornecimento"]), capacidade, normalizar_unidade(registro["siglaUnidadeMedida"]) or None


def comparar_medianas(precos: list[bps.PrecoEmSaude], registros: list[dict], desde: int) -> dict:
    """A mediana do mesmo código na mesma unidade, nas duas fontes, com as compras do mesmo período."""
    do_bps, do_compras, descricoes = defaultdict(list), defaultdict(list), {}
    for preco in precos:
        if int(preco.data[:4]) >= desde:
            do_bps[preco.codigo, (preco.unidade, preco.capacidade, preco.medida)].append(preco.preco)
            descricoes[preco.codigo] = preco.descricao
    for registro in registros:
        if registro["dataCompra"] and int(registro["dataCompra"][:4]) >= desde and classe_do_criterio(registro) == PRECO_UNITARIO \
                and registro["precoUnitario"] > 0:
            do_compras[registro["codigoItemCatalogo"], _embalagem(registro)].append(registro["precoUnitario"])
    em_comum = [chave for chave in do_compras if chave in do_bps]
    bastam = [chave for chave in em_comum if min(len(do_compras[chave]), len(do_bps[chave])) >= MINIMO_DE_CADA_LADO]
    grupos = []
    for codigo, embalagem in sorted(bastam, key=lambda chave: (-min(len(do_compras[chave]), len(do_bps[chave])), chave[0])):
        dos_dois = [quartis(lado[codigo, embalagem]) for lado in (do_compras, do_bps)]
        grupos.append({"codigo": codigo, "descricao": descricoes[codigo], "unidade": _por_extenso(embalagem),
                       "compras_gov": dos_dois[0], "bps": dos_dois[1], "mediana_do_bps_sobre_a_outra": arredondar(razao_finita(dos_dois[1]["mediana"], dos_dois[0]["mediana"]), 3)})
    return {"desde": desde, "grupos_no_cache_com_codigo_do_bps": sum(codigo in descricoes for codigo, _ in do_compras),
            "com_a_mesma_unidade": len(em_comum), "minimo_de_precos_de_cada_lado": MINIMO_DE_CADA_LADO, "grupos": grupos}


# ---------- variação ----------

def agrupar(precos: Iterable[bps.PrecoEmSaude], quem="compra") -> dict[tuple, list[tuple]]:
    grupos = defaultdict(list)
    for preco in precos:
        grupos[preco.codigo, preco.unidade, preco.capacidade, preco.medida].append((getattr(preco, quem), preco.preco))
    return grupos


def medir_variacao(precos: list[bps.PrecoEmSaude], ultimo: int) -> dict:
    recentes = [preco for preco in precos if int(preco.data[:4]) > ultimo - RECENTES]
    comuns = sorted(agrupar(recentes).items(), key=lambda par: (-len(par[1]), par[0][0]))[:10]
    descricoes = {preco.codigo: preco.descricao for preco in recentes}
    ufs = defaultdict(set)
    for preco in recentes:
        ufs[preco.codigo, preco.unidade, preco.capacidade, preco.medida].add(preco.uf)
    return {
        "por_ano": {str(ano): descrever_grupos(agrupar(preco for preco in precos if preco.data[:4] == str(ano)))
                    for ano in sorted({int(preco.data[:4]) for preco in precos})},
        f"ultimos_{RECENTES}_anos": descrever_grupos(agrupar(recentes)),
        f"ultimos_{RECENTES}_anos_por_comprador": descrever_grupos(agrupar(recentes, "comprador")),
        "materiais_com_mais_precos": [
            {"codigo": chave[0], "descricao": descricoes[chave[0]], "unidade": _por_extenso(chave[1:]), "precos": len(pares), "ufs": len(ufs[chave]),
             "mediana": round((variacao := servicos.medir_variacao(pares)).mediana, 4), "entre_precos": arredondar(variacao.entre_precos, 2),
             "passa_na_regra": servicos.motivo_do_grupo(variacao) is None} for chave, pares in comuns]}


# ---------- medição ----------

def pedidos_desta_medicao(coletor: Coletor, usados: set[str]) -> dict:
    """Pedidos de rede por domínio aos endereços desta medição, com os de EXPLORACAO. Conta tudo até esta execução."""
    linhas = map(json.loads, (coletor.pasta / "_registro.jsonl").read_text(encoding="utf-8").splitlines())
    da_medicao = [linha for linha in linhas if linha["quando"] >= DESDE and linha["url"] in usados | set(EXPLORACAO)]
    if faltam := usados - {linha["url"] for linha in da_medicao}:
        raise MedicaoParada(f"O registro de chamadas não tem {len(faltam)} pedidos desta medição: rode o passo baixar")
    por_dominio = defaultdict(Counter)
    for linha in da_medicao:
        por_dominio[linha["dominio"]][str(linha["status"])] += 1
    return {"total": len(da_medicao), "de_exploracao": sum(linha["url"] in EXPLORACAO for linha in da_medicao),
            "por_dominio_e_status": {dominio: dict(sorted(status.items())) for dominio, status in sorted(por_dominio.items())}}


def _lista_da_cmed() -> Path:
    manifesto = ref.ler_manifesto(REFERENCIAS)
    nomes = sorted(nome for nome in manifesto if re.fullmatch(r"cmed/lista_pmvg_[0-9]{8}\.xlsx", nome))
    if not nomes or not ref.integro(REFERENCIAS, nomes[-1], manifesto):
        raise MedicaoParada("Falta em dados/ a lista da CMED da medição 20")
    return REFERENCIAS / nomes[-1]


def medir(pasta: Path) -> None:
    m, manifesto, da_cmed = m16.medicao_sem_rede(), ref.ler_manifesto(pasta), _lista_da_cmed()
    pagina_do_conjunto = _pagina_do_conjunto(m)
    arquivos = {**PAGINAS, **DOCUMENTOS, **PLANILHAS, **arquivos_do_portal(ler_conjunto(pagina_do_conjunto))}
    if not all(ref.integro(pasta, nome, manifesto) for nome in arquivos):
        raise MedicaoParada("Falta um arquivo, ou ele não bate com o manifesto: rode o passo baixar")
    paginas = {nome: (pasta / nome).read_text(encoding="utf-8") for nome in PAGINAS}
    caminhos = {int(nome[6:10]): pasta / nome for nome in arquivos if nome.endswith("_csv.zip")}
    ultimo, pessoas, contagem, inicio = max(caminhos), Pessoas(), Counter(), time.perf_counter()

    precos = list(bps.ler_precos(caminhos.values(), contagem))
    segundos = round(time.perf_counter() - inicio)
    if len(precos) != contagem[bps.ACEITOS] or contagem[bps.REGISTROS] != len(precos) + sum(contagem[motivo] for motivo in bps.MOTIVOS):
        raise MedicaoParada("Os registros lidos não são os aceitos mais os que ficaram de fora")
    brutos, contas, codigos = ler_brutos(caminhos, pessoas)
    if len(brutos) != contagem[bps.REGISTROS]:
        raise MedicaoParada("As duas leituras do BPS não têm o mesmo número de registros")
    registros = list(m16.ler_registros(m)["registros"].values())
    for registro in registros:
        pessoas.anotar(normalizar_documento(registro["niFornecedor"]), registro["nomeFornecedor"] or "")

    conteudo = {
        "tipo": "contagem de arquivos inteiros; os registros do Compras.gov.br são os do cache e não são amostra aleatória",
        "pedidos_de_rede": pedidos_desta_medicao(m.coletor, {CONJUNTO, *arquivos.values()}),
        "arquivos": {nome: {campo: manifesto[nome][campo] for campo in ("url", "bytes", "tipo", "sha256", "coletado_em", "segundos")}
                     for nome in sorted(arquivos)},
        "origem": descrever_origem(paginas, pagina_do_conjunto),
        "csv": descrever_arquivos(pasta, caminhos),
        "leitura_do_modulo": {"segundos": segundos, "contagem": {nome: contagem[nome] for nome in (bps.REGISTROS, bps.ACEITOS, *bps.MOTIVOS)}},
        "por_ano": {str(ano): descrever_ano(conta) for ano, conta in sorted(contas.items())},
        "parcela_vazia_por_coluna_no_ultimo_ano": {coluna: proporcao(contas[ultimo].vazias[coluna], contas[ultimo].linhas)
                                                   for coluna in bps.COLUNAS if contas[ultimo].vazias[coluna]},
        "planilhas_do_gov_br": conferir_planilhas([pasta / nome for nome in PLANILHAS], brutos),
        "privacidade": descrever_pessoas(contas.values()),
        "catalogo": comparar_catalogo(brutos, codigos, codigos_do_cache(m, registros), baixar_pdms(m)),
        "cmed": comparar_com_a_cmed(precos, codigos, ref.ler_cmed(da_cmed)),
        "compras_gov": {"repeticao": medir_repeticao(brutos, registros, orgaos_do_compras(m)),
                        "medianas": comparar_medianas(precos, registros, ultimo - COMPARAVEIS + 1)},
        "variacao": medir_variacao(precos, ultimo),
        "ressalvas": [
            "Quem digita o registro é o comprador, e o arquivo não diz se alguém conferiu.",
            "Poucos municípios registram, e os compradores mudam de um ano para outro: nenhuma conta vale para o país.",
            "O ano corrente e o anterior ainda recebem registros: as contagens deles vão crescer.",
            "Código e unidade iguais não garantem o mesmo preço: há preço de caixa lançado numa unidade menor nas duas fontes.",
            "O arquivo não traz link para o registro original, nem a chave do Compras.gov.br ou do PNCP.",
            "As contagens de citação a paciente procuram palavras, e não nomes: podem contar a mais e a menos.",
            "A lista da CMED é posterior a quase todas as compras comparadas, e a alíquota de ICMS do comprador não é conhecida.",
            "A classe do fornecedor sai só do documento e da razão social: o cadastro do CNPJ não foi consultado."]}
    pessoas.conferir(json.dumps(conteudo, ensure_ascii=False))
    gravar("m24_bps", __doc__.splitlines()[0], m, conteudo)


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m investigacao.m24_bps", description=__doc__.splitlines()[0])
    leitor.add_argument("passo", choices=("baixar", "medir"))
    leitor.add_argument("--pasta", type=Path, default=PASTA, help="pasta dos arquivos (padrão: dados/bps)")
    opcoes = leitor.parse_args(argumentos)
    try:
        {"baixar": baixar, "medir": medir}[opcoes.passo](opcoes.pasta)
    except (MedicaoParada, m16.MedicaoInterrompida, ref.ReferenciaInvalida, ref.FonteNaoEntregou, bps.BpsInvalido) as erro:
        print(erro, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
