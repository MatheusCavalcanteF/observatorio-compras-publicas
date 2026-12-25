"""Medição 20: preços de referência da ANP e da CMED, e o que dá para comparar com as compras do Compras.gov.br.

Dois passos:

    python -m investigacao.m20_referencias baixar   # rede: só www.gov.br, no teto da investigação
    python -m investigacao.m20_referencias medir    # sem rede

Os arquivos ficam em `dados/referencias/`, fora do Git, com um manifesto de endereço, tamanho e SHA-256. O que já está no manifesto e
bate com ele não é pedido de novo; para uma edição mais nova, use outra pasta em --pasta.

Fontes
------
- ANP, levantamento de preços de combustíveis: CSV por posto e dia, um arquivo por mês e grupo de produtos e um por semestre; e a planilha oficial
  com a média mensal por estado, que serve para conferir a agregação daqui.
- CMED, listas ao governo (PMVG) e ao consumidor (PMC), em XLSX, e a página das edições antigas.

O nome dos arquivos mensais da ANP muda sem regra, e o das listas da CMED leva data e hora. Os endereços saem das páginas, não de um padrão.

Compras.gov.br
--------------
Nenhum pedido: o catálogo e os registros são os do cache das medições 3, 5 e 6. Os registros de preço não são amostra aleatória; a razão
com a ANP descreve essas compras e mostra que a conta funciona, e não quanto o governo paga em relação à bomba.

O casamento com a CMED é uma contagem do que o texto permite: mesmo princípio ativo, depois a mesma concentração. Ele não identifica
a apresentação comprada, porque o Compras.gov.br não informa registro, EAN nem código GGREM.

O resultado traz contagens, esquemas e nomes de produto e de substância. Nome, CNPJ e endereço de posto ficam só na leitura.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from investigacao import estatistica
from investigacao import m03_amostra_itens as m03
from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao.coleta import Coletor
from investigacao.comum import PASTA_DADOS, Medicao, baixar_pdms, gravar, proporcao
from investigacao.m05_precos import PRECO_UNITARIO, classe_do_criterio, unidade_de
from investigacao.m10_outras_fontes import SONDAS
from investigacao.texto import sem_acentos
from observatorio import referencias as ref

PASTA = PASTA_DADOS / "referencias"
MANIFESTO = "manifesto.json"
GOV = "https://www.gov.br"
CMED = GOV + "/anvisa/pt-br/assuntos/medicamentos/cmed/precos"
PAGINAS = {
    "paginas/anp.html": GOV + "/anp/pt-br/centrais-de-conteudo/dados-abertos/serie-historica-de-precos-de-combustiveis",
    "paginas/cmed.html": CMED,
    "paginas/cmed_anos_anteriores.html": CMED + "/anos-anteriores",
}
MESES = "Janeiro Fevereiro Março Abril Maio Junho Julho Agosto Setembro Outubro Novembro Dezembro".split()
GRUPOS = ("gasolina-etanol", "diesel-gnv", "glp")
SEMESTRES = 2
CLASSE_DE_MEDICAMENTO = 6505
CLASSES_DE_COMBUSTIVEL = (9130, 9140)


# ---------- páginas ----------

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
        if "/shpc/dsan/" in endereco and achado and achado[1] in MESES and grupo:
            saida[(f"{achado[2]}-{MESES.index(achado[1]) + 1:02d}", grupo)] = endereco
    return saida


def semestrais_da_anp(pagina: str, grupo: str) -> dict[str, str]:
    """Endereço por semestre, como "2026-1", do mais novo para o mais antigo. `grupo` é "ca" (automotivos) ou "glp"."""
    achados = ((re.fullmatch(r"([12])[º°] semestre de ([0-9]{4})", texto), endereco) for endereco, texto in ligacoes(pagina))
    lista = {f"{achado[2]}-{achado[1]}": endereco for achado, endereco in achados if achado and f"/shpc/dsas/{grupo}/" in endereco}
    return dict(sorted(lista.items(), reverse=True))


def listas_da_cmed(pagina: str) -> dict[str, str]:
    """As listas em vigor: "pmvg" (governo) e "pmc" (consumidor)."""
    achados = ((re.fullmatch(r"lista_(pmvg|pmc)_.*\.xlsx", nome_do_arquivo(endereco)), endereco) for endereco, _ in ligacoes(pagina))
    return {achado[1]: endereco for achado, endereco in achados if achado}


def planilha_dos_estados(coletor: Coletor) -> str:
    """Endereço da média mensal por estado, tirado da página que a medição 10 guardou no cache."""
    pagina = coletor.obter(next(endereco for nome, endereco, _ in SONDAS if nome.startswith("ANP"))).texto()
    return next(endereco for endereco, _ in ligacoes(pagina) if nome_do_arquivo(endereco) == "mensal-estados-desde-jan2013.xlsx")


# ---------- download ----------

def ler_manifesto(pasta: Path) -> dict[str, dict]:
    caminho = pasta / MANIFESTO
    return json.loads(caminho.read_text(encoding="utf-8")) if caminho.is_file() else {}


def integro(pasta: Path, nome: str, manifesto: dict[str, dict]) -> bool:
    caminho = pasta / nome
    return nome in manifesto and caminho.is_file() and hashlib.sha256(caminho.read_bytes()).hexdigest() == manifesto[nome]["sha256"]


def baixar(pasta: Path, coletor: Coletor | None = None) -> None:
    coletor, manifesto = coletor or Coletor(), ler_manifesto(pasta)

    def trazer(nome: str, endereco: str) -> None:
        if integro(pasta, nome, manifesto):
            return
        if (pasta / nome).exists():
            raise ref.ReferenciaInvalida(f"{nome} não bate com o manifesto: mova o arquivo ou use outra pasta")
        inicio = time.perf_counter()
        manifesto[nome] = {**ref.baixar(coletor, endereco, pasta / nome), "segundos": round(time.perf_counter() - inicio, 2)}
        (pasta / MANIFESTO).write_text(json.dumps(manifesto, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")

    for nome, endereco in PAGINAS.items():
        trazer(nome, endereco)
    anp, cmed = ((pasta / nome).read_text(encoding="utf-8") for nome in ("paginas/anp.html", "paginas/cmed.html"))
    mensais = mensais_da_anp(anp)
    mes = max(mes for mes, _ in mensais if all((mes, grupo) in mensais for grupo in GRUPOS))
    for grupo in GRUPOS:
        trazer(f"anp/{mes}-{grupo}.csv", mensais[(mes, grupo)])
    trazer("anp/metadados.pdf", next(endereco for endereco, _ in ligacoes(anp) if "/shpc/metadados" in endereco))
    trazer("anp/mensal-estados-desde-jan2013.xlsx", planilha_dos_estados(coletor))
    for endereco in list(semestrais_da_anp(anp, "ca").values())[:SEMESTRES]:
        trazer(f"anp/{nome_do_arquivo(endereco)}", endereco)
    for tipo, endereco in listas_da_cmed(cmed).items():
        trazer(f'cmed/lista_{tipo}_{re.search(r"[0-9]{8}", nome_do_arquivo(endereco))[0]}.xlsx', endereco)
    print(f"{len(manifesto)} arquivos em {pasta}", file=sys.stderr)


# ---------- ANP ----------

def quartis(valores: list[float], casas: int = 4) -> dict | None:
    ordenados = sorted(valores)
    if not ordenados:
        return None
    return {"n": len(ordenados), "minimo": round(ordenados[0], casas),
            **{nome: round(estatistica.quantil(ordenados, fracao), casas) for nome, fracao in (("q1", 0.25), ("mediana", 0.5), ("q3", 0.75))},
            "maximo": round(ordenados[-1], casas)}


def medir_anp(pasta: Path, nomes: list[str]) -> tuple[dict, dict]:
    contas = {campo: Counter() for campo in ("mes", "produto", "municipio")}

    def contando():
        for coleta in ref.ler_anp(pasta / nome for nome in nomes):
            contas["mes"][f"{coleta.dia:%Y-%m}"] += 1
            contas["produto"][coleta.produto] += 1
            contas["municipio"][(coleta.uf, coleta.municipio)] += 1
            yield coleta
    inicio = time.perf_counter()
    resumos = ref.agregar_anp(contando())
    segundos = round(time.perf_counter() - inicio, 1)
    postos = [resumo.postos for resumo in resumos.values()]
    ultimo = max(contas["mes"])
    return resumos, {
        "coletas": sum(contas["mes"].values()), "por_mes": dict(sorted(contas["mes"].items())),
        "por_produto": dict(contas["produto"].most_common()),
        "unidade_por_produto": ref.UNIDADE_DO_PRODUTO, "municipios": len(contas["municipio"]), "ufs": len({uf for uf, _ in contas["municipio"]}),
        "grupos_de_mes_uf_e_produto": len(resumos), "coletas_por_posto_e_mes": round(sum(r.coletas for r in resumos.values()) / sum(postos), 2),
        "grupos_com_menos_postos_que": {str(n): sum(1 for quantos in postos if quantos < n) for n in (3, 5, 10, 20)},
        "postos_por_grupo": quartis(postos, 0),
        "mediana_das_ufs_no_ultimo_mes": {produto: quartis([r.mediana for r in resumos.values() if r.mes == ultimo and r.produto == produto], 2)
                                          for produto in ref.UNIDADE_DO_PRODUTO},
        "segundos_para_ler_e_agregar": segundos}


def formas_do_csv(pasta: Path, nomes: list[str]) -> dict:
    """Como os arquivos escrevem os campos que mudam de um para outro. Só o desenho: algarismo vira 9."""
    saida = {}
    for nome in nomes:
        with ref._csv_da_anp(pasta / nome) as linhas:
            next(linhas)
            preco, unidade, cnpj, compra = Counter(), Counter(), Counter(), 0
            for campos in linhas:
                preco[re.sub("[0-9]", "9", campos[12])] += 1
                unidade[campos[14]] += 1
                cnpj[re.sub("[0-9]", "9", campos[4])] += 1
                compra += bool(campos[13].strip())
        saida[nome] = {"preco": dict(preco.most_common()), "unidade": dict(unidade.most_common()), "cnpj_do_posto": dict(cnpj.most_common()),
                       "linhas_com_valor_de_compra": compra}
    return saida


_ESTADOS = dict(zip("ACRE ALAGOAS AMAPA AMAZONAS BAHIA CEARA DISTRITO_FEDERAL ESPIRITO_SANTO GOIAS MARANHAO MATO_GROSSO MATO_GROSSO_DO_SUL "
                    "MINAS_GERAIS PARA PARAIBA PARANA PERNAMBUCO PIAUI RIO_DE_JANEIRO RIO_GRANDE_DO_NORTE RIO_GRANDE_DO_SUL RONDONIA RORAIMA "
                    "SANTA_CATARINA SAO_PAULO SERGIPE TOCANTINS".split(),
                    "AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO".split()))
_PRODUTOS = {"GASOLINA COMUM": "GASOLINA", "GASOLINA ADITIVADA": "GASOLINA ADITIVADA", "ETANOL HIDRATADO": "ETANOL", "OLEO DIESEL": "DIESEL",
             "OLEO DIESEL S10": "DIESEL S10", "GNV": "GNV", "GLP": "GLP"}


def ler_estados(caminho: Path) -> list[dict]:
    """A planilha oficial da média mensal por estado, de janeiro de 2013 em diante."""
    linhas, cabecalho = [], None
    with ref.abrir_planilha(caminho) as planilha:
        for _, celulas in planilha.linhas(next(iter(planilha.folhas))):
            if cabecalho is None:
                cabecalho = celulas if celulas.get("A") == "MÊS" else None
                continue
            linha = {cabecalho[letra]: valor for letra, valor in celulas.items()}
            dia = date(1899, 12, 30) + timedelta(days=int(linha["MÊS"]))
            linhas.append({"mes": f"{dia:%Y-%m}", "uf": _ESTADOS[linha["ESTADO"].replace(" ", "_")], "produto": _PRODUTOS[linha["PRODUTO"]],
                           "unidade": linha["UNIDADE DE MEDIDA"], "contagem": int(linha["NÚMERO DE POSTOS PESQUISADOS"]),
                           "media": float(linha["PREÇO MÉDIO REVENDA"]), "minimo": float(linha["PREÇO MÍNIMO REVENDA"]),
                           "maximo": float(linha["PREÇO MÁXIMO REVENDA"])})
    return linhas


def conferir_com_a_planilha(resumos: dict, coletas_por_grupo: dict[tuple, list[float]], oficiais: list[dict], mes: str) -> dict:
    """A agregação daqui contra a oficial, no mesmo mês."""
    pares = [(linha, resumos.get((mes, linha["uf"], linha["produto"]))) for linha in oficiais if linha["mes"] == mes]
    achados = [(linha, resumo) for linha, resumo in pares if resumo]
    medias = [linha["media"] / statistics.fmean(coletas_por_grupo[(mes, linha["uf"], linha["produto"])]) - 1 for linha, _ in achados]
    return {"mes": mes, "grupos_na_planilha": len(pares), "grupos_em_comum": len(achados),
            "minimo_e_maximo_iguais": sum(1 for linha, r in achados
                                          if (round(linha["minimo"], 2), round(linha["maximo"], 2)) == (r.minimo, r.maximo)),
            "numero_de_postos_igual_ao_de_coletas": sum(1 for linha, r in achados if linha["contagem"] == r.coletas),
            "numero_de_postos_igual_ao_de_postos_distintos": sum(1 for linha, r in achados if linha["contagem"] == r.postos),
            "media_oficial_igual_a_simples_ate_um_centavo": sum(1 for linha, _ in achados if abs(
                linha["media"] - statistics.fmean(coletas_por_grupo[(mes, linha["uf"], linha["produto"])])) <= 0.01),
            "diferenca_relativa_da_media_oficial_para_a_simples": quartis(medias)}


# ---------- CMED ----------

def descrever_edicoes(pagina: str) -> dict:
    """Quantas edições antigas a página oferece, por ano, destino e formato."""
    contagem = defaultdict(Counter)
    for endereco, _ in ligacoes(pagina):
        nome = nome_do_arquivo(endereco).lower()
        if formato := re.search(r"\.(xlsx?|pdf|ods|csv)$", nome):
            ano = re.search(r"_(20[0-9]{2})[0-9]{4}_", nome)
            destino = "governo" if re.search("gov|pmvg", nome) else "consumidor" if re.search("site|pmc", nome) else "outro"
            contagem[ano[1] if ano else "sem data no nome"][f"{destino}, {formato[1]}"] += 1
    return {ano: dict(sorted(contagem[ano].items())) for ano in sorted(contagem)}


def ean_valido(ean: str) -> bool:
    soma = sum(int(algarismo) * (3 if posicao % 2 else 1) for posicao, algarismo in enumerate(reversed(ean[:-1]), 1))
    return (10 - soma % 10) % 10 == int(ean[-1])


def palavras(nome: str) -> frozenset[str]:
    """"CLORIDRATO DE MEPIVACAÍNA" e "MEPIVACAÍNA CLORIDRATO" dão no mesmo."""
    return frozenset(re.findall(r"[A-Z0-9]+", sem_acentos(nome).upper())) - {"DE", "DA", "DO", "DAS", "DOS", "E"}


_CONCENTRACAO = re.compile(r"[0-9]+(?:[.,][0-9]+)? ?(?:MG/ML|MCG/ML|MG/G|UI/ML|MCG|MG|G|UI)(?![A-Z/]| ?\+)")


def concentracao(texto: str) -> str | None:
    """A concentração, se o texto trouxer uma só no lugar esperado. Associação e porcentagem ficam de fora."""
    achado = _CONCENTRACAO.match(sem_acentos(texto).upper().strip())
    return achado[0].replace(" ", "").replace(".", ",") if achado else None


def concentracao_do_catalogo(descricao: str) -> str | None:
    partes = [pedaco.split(":", 1) for pedaco in sem_acentos(descricao).upper().split(", ") if ":" in pedaco]
    valores = {concentracao(valor) for rotulo, valor in partes if rotulo.strip() in ("DOSAGEM", "CONCENTRACAO") and "+" not in valor}
    return valores.pop() if len(valores) == 1 else None


def espalhamento(apresentacoes: list[ref.Apresentacao], aliquota: str = "18%") -> tuple[float, int] | None:
    """Maior sobre menor limite por comprimido, cápsula ou drágea entre apresentações que o Compras.gov.br não distingue."""
    valores = []
    for item in apresentacoes:
        limite, conteudo = ref.limite_para_o_governo(item, aliquota), ref.unidades_na_embalagem(item.apresentacao)
        if limite and conteudo:
            valores.append(limite[0] / conteudo[1])
    return (max(valores) / min(valores), len(valores)) if len(valores) > 1 else None


def medir_cmed(lista: ref.ListaDaCmed) -> dict:
    itens, posicao = lista.apresentacoes, ref.ALIQUOTAS.index("18%")
    razoes = {nome: [item.pmvg[posicao] / item.pf[posicao] for item in itens if item.cap is cap]
              for nome, cap in (("com_cap", True), ("sem_cap", False))}
    solidos = [conteudo for item in itens if (conteudo := ref.unidades_na_embalagem(item.apresentacao))]
    eans = Counter(item.eans[0] for item in itens if item.eans)
    por_substancia = defaultdict(list)
    for item in itens:
        if (conteudo := ref.unidades_na_embalagem(item.apresentacao)) and (dose := concentracao(item.apresentacao)) and len(item.substancias) == 1:
            por_substancia[(palavras(item.substancias[0]), dose, conteudo[0])].append(item)
    grupos = [medida[0] for grupo in por_substancia.values() if (medida := espalhamento(grupo))]
    return {
        "publicada_em": lista.publicada_em.isoformat(), "apresentacoes": len(itens), "substancias": len({item.substancias for item in itens}),
        "associacoes": sum(1 for item in itens if len(item.substancias) > 1), "aliquotas": list(ref.ALIQUOTAS),
        "por_regime": dict(Counter(item.regime for item in itens).most_common()), "com_cap": sum(item.cap for item in itens),
        "sem_limite_por_ser_liberado": sum(1 for item in itens if item.regime == ref.LIBERADO),
        "marcadas_como_isentas": {"confaz_87": sum(item.confaz_87 for item in itens), "icms_zero": sum(item.icms_zero for item in itens),
                                  "uma_das_duas": sum(item.confaz_87 or item.icms_zero for item in itens)},
        "com_nota_em_analise_recursal": sum(1 for item in itens if item.analise_recursal),
        "coluna_pmvg_sobre_pf_a_18": {nome: quartis(valores) for nome, valores in razoes.items()},
        "sem_cap_com_coluna_pmvg_menor_que_o_pf": sum(1 for item in itens if not item.cap and item.pmvg[posicao] < item.pf[posicao]),
        "ean": {"sem_ean": sum(1 for item in itens if not item.eans), "eans_em_mais_de_uma_apresentacao": sum(1 for n in eans.values() if n > 1),
                "primeiro_ean_com_digito_verificador_errado": sum(n for ean, n in eans.items() if not ean_valido(ean))},
        "pf_a_23_sobre_pf_a_0": quartis([item.pf[ref.ALIQUOTAS.index("23%")] / item.pf[ref.ALIQUOTAS.index("0%")] for item in itens]),
        "unidade_por_embalagem": {"apresentacoes_com_quantidade_clara": len(solidos), "parcela": proporcao(len(solidos), len(itens)),
                                  "por_unidade": dict(Counter(unidade for unidade, _ in solidos).most_common())},
        "mesma_substancia_concentracao_e_unidade": {
            "grupos_com_duas_ou_mais": len(grupos), "maior_limite_sobre_o_menor": quartis(grupos, 2),
            "grupos_em_que_passa_de_2": sum(1 for razao in grupos if razao > 2)}}


# ---------- Compras.gov.br, só do cache ----------

def codigos_do_cache(m: Medicao, registros: list[dict]) -> dict[int, tuple[int, str, str]]:
    """Classe, nome do PDM e descrição de cada código visto nas medições 3, 5 e 6."""
    codigos = {}
    for pagina in m03.coletar(m)[3]:
        for item in pagina["itens"]:
            if item["codigoClasse"] is not None:
                codigos[item["codItemCatalogo"]] = (item["codigoClasse"], item["nomePdm"], item["descricaodetalhada"] or "")
    for registro in registros:
        codigos[registro["codigoItemCatalogo"]] = (registro["codigoClasse"], registro["nomePdm"], registro["descricaoItem"] or "")
    return codigos


def comparar_combustiveis(registros: list[dict], resumos: dict) -> dict:
    """As compras de combustível do cache contra a mediana da ANP no mesmo mês e UF."""
    contas, motivos, razoes, meses = Counter(), Counter(), defaultdict(list), {mes for mes, _, _ in resumos}
    for registro in registros:
        if registro["codigoClasse"] not in CLASSES_DE_COMBUSTIVEL:
            continue
        contas["registros"] += 1
        produto = ref.PRODUTO_DO_CODIGO.get(registro["codigoItemCatalogo"])
        if produto is None:
            contas["codigo_sem_produto_equivalente_na_anp"] += 1
        elif classe_do_criterio(registro) != PRECO_UNITARIO:
            contas["criterio_que_nao_e_preco_unitario"] += 1
        else:
            contas["comparaveis_pelo_codigo_e_criterio"] += 1
            compra = ref.Compra(registro["precoUnitario"], ref.unidade_fisica(unidade_de(registro)), date.fromisoformat(registro["dataCompra"][:10]),
                                registro["estado"])
            resultado = ref.comparar_com_referencia(compra, ref.referencia_da_anp(resumos, f"{compra.dia:%Y-%m}", compra.uf, produto))
            fora = f"{compra.dia:%Y-%m}" not in meses
            motivos["mês que não foi baixado da ANP" if fora else resultado.motivo or "comparado"] += 1
            if resultado.razao is not None:
                razoes[produto].append(resultado.razao)
    todas = [razao for lista in razoes.values() for razao in lista]
    return {**contas, "resultado": dict(motivos.most_common()),
            "razao_do_preco_da_compra_para_a_mediana_da_anp": {**{produto: quartis(lista) for produto, lista in sorted(razoes.items())},
                                                               "todos": quartis(todas)},
            "comparados_dentro_de_20_por_cento": proporcao(sum(1 for razao in todas if 0.8 <= razao <= 1.2), len(todas)),
            "razao_abaixo_da_metade_ou_acima_do_dobro": sum(1 for razao in todas if not 0.5 <= razao <= 2)}


def casar_medicamentos(codigos: dict[int, tuple[int, str, str]], pdms: list[dict], registros: list[dict], lista: ref.ListaDaCmed) -> dict:
    """Até onde o texto do catálogo chega perto de uma apresentação da CMED."""
    por_substancia = defaultdict(list)
    for item in lista.apresentacoes:
        if len(item.substancias) == 1:
            por_substancia[palavras(item.substancias[0])].append(item)
    ativos = [pdm for pdm in pdms if pdm["codigoClasse"] == CLASSE_DE_MEDICAMENTO and pdm["statusPdm"]]
    contas, apresentacoes, espalhados = Counter(), [], []
    for classe, nome, descricao in codigos.values():
        if classe != CLASSE_DE_MEDICAMENTO:
            continue
        contas["codigos"] += 1
        candidatas = por_substancia.get(palavras(nome), [])
        dose = concentracao_do_catalogo(descricao)
        if not candidatas:
            contas["sem_substancia_de_mesmo_nome"] += 1
        elif dose is None:
            contas["sem_uma_concentracao_simples_na_descricao"] += 1
        elif not (iguais := [item for item in candidatas if concentracao(item.apresentacao) == dose]):
            contas["sem_apresentacao_na_mesma_concentracao"] += 1
        else:
            contas["com_apresentacao_na_mesma_concentracao"] += 1
            contas["com_uma_apresentacao_so"] += len(iguais) == 1
            apresentacoes.append(len(iguais))
            if medida := espalhamento(iguais):
                espalhados.append(medida[0])
    return {"pdms_ativos_da_classe": len(ativos),
            "pdms_com_nome_igual_ao_de_uma_substancia": sum(1 for pdm in ativos if palavras(pdm["nomePdm"]) in por_substancia),
            "codigos_no_cache": dict(contas), "apresentacoes_por_codigo_casado": quartis(apresentacoes, 0),
            "maior_limite_sobre_o_menor_no_mesmo_codigo": quartis(espalhados, 2),
            "registros_de_preco_no_cache": sum(1 for registro in registros if registro["codigoClasse"] == CLASSE_DE_MEDICAMENTO),
            "registros_posteriores_a_publicacao_da_lista": sum(1 for registro in registros if registro["codigoClasse"] == CLASSE_DE_MEDICAMENTO
                                                               and registro["dataCompra"][:10] >= lista.publicada_em.isoformat()),
            "campos_do_registro_com_ean_registro_ou_ggrem": sorted({campo for registro in registros for campo in registro
                                                                    if re.search("ean|gtin|ggrem|anvisa|registro", campo, re.I)})}


# ---------- medição ----------

def medir(pasta: Path) -> None:
    manifesto = ler_manifesto(pasta)
    if not manifesto or not all(integro(pasta, nome, manifesto) for nome in manifesto):
        raise ref.ReferenciaInvalida("Os arquivos não estão na pasta ou não batem com o manifesto: rode o passo baixar")
    brutos = sorted(nome for nome in manifesto if nome.startswith("anp/") and nome.endswith((".csv", ".zip")))
    resumos, anp = medir_anp(pasta, brutos)
    ultimo = max(anp["por_mes"])
    do_ultimo_mes = [nome for nome in brutos if ultimo in nome]
    por_grupo = defaultdict(list)
    for coleta in ref.ler_anp(pasta / nome for nome in do_ultimo_mes):
        por_grupo[(ultimo, coleta.uf, coleta.produto)].append(coleta.preco)
    oficiais = ler_estados(pasta / "anp/mensal-estados-desde-jan2013.xlsx")
    meses = sorted({linha["mes"] for linha in oficiais})
    pagina_da_anp = (pasta / "paginas/anp.html").read_text(encoding="utf-8")
    mensais = mensais_da_anp(pagina_da_anp)

    inicio = time.perf_counter()
    lista = ref.ler_cmed(pasta / next(nome for nome in manifesto if "lista_pmvg" in nome))
    segundos_da_cmed = round(time.perf_counter() - inicio, 1)
    m = m16.medicao_sem_rede()
    registros = list(m16.ler_registros(m)["registros"].values())
    pdms, codigos = baixar_pdms(m), codigos_do_cache(m, registros)
    combustiveis = {codigo: valor for codigo, valor in codigos.items() if valor[0] in CLASSES_DE_COMBUSTIVEL or codigo in ref.PRODUTO_DO_CODIGO}
    gravar("m20_referencias", __doc__.splitlines()[0], m, {
        "tipo": "contagem dos arquivos das duas fontes e cruzamento com o cache; as compras do cache não são amostra aleatória",
        "arquivos": {nome: {campo: dados[campo] for campo in ("url", "bytes", "tipo", "sha256", "coletado_em", "segundos")}
                     for nome, dados in sorted(manifesto.items())},
        "anp": {
            "colunas": list(ref.CABECALHO_DA_ANP),
            "na_pagina": {
                "meses_por_grupo": {grupo: len([mes for mes, qual in mensais if qual == grupo]) for grupo in GRUPOS}, "primeiro_mes": min(mensais)[0],
                "ultimo_mes": max(mensais)[0], "semestres_de_automotivos": len(semestrais_da_anp(pagina_da_anp, "ca")),
                "semestres_de_glp": len(semestrais_da_anp(pagina_da_anp, "glp")), "primeiro_semestre": min(semestrais_da_anp(pagina_da_anp, "ca")),
                "desenhos_de_nome_nos_arquivos_mensais": len({re.sub("[0-9]", "9", nome_do_arquivo(endereco)).replace(grupo, "GRUPO")
                                                              for (_, grupo), endereco in mensais.items()})},
            "lidos": brutos, **anp, "formas_escritas": formas_do_csv(pasta, brutos),
            "planilha_oficial_por_estado": {
                "linhas": len(oficiais), "primeiro_mes": meses[0], "ultimo_mes": meses[-1],
                "meses_que_faltam": [mes for mes in m03.meses_entre(meses[0], meses[-1]) if mes not in meses],
                "unidades_escritas": dict(Counter(linha["unidade"] for linha in oficiais).most_common()),
                "conferencia": conferir_com_a_planilha(resumos, por_grupo, oficiais, ultimo)}},
        "cmed": {**medir_cmed(lista), "segundos_para_ler": segundos_da_cmed,
                 "edicoes_anteriores_na_pagina": descrever_edicoes((pasta / "paginas/cmed_anos_anteriores.html").read_text(encoding="utf-8"))},
        "compras_gov": {
            "combustiveis": {
                "codigos_no_cache": [{"codigo": codigo, "descricao": " ".join(descricao.split()), "produto_da_anp": ref.PRODUTO_DO_CODIGO.get(codigo)}
                                     for codigo, (_, _, descricao) in sorted(combustiveis.items())],
                "pdms_ativos_nas_classes_9130_e_9140": sum(1 for pdm in pdms if pdm["codigoClasse"] in CLASSES_DE_COMBUSTIVEL and pdm["statusPdm"]),
                **comparar_combustiveis(registros, resumos)},
            "medicamentos": casar_medicamentos(codigos, pdms, registros, lista)},
    })


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m investigacao.m20_referencias", description=__doc__.splitlines()[0])
    leitor.add_argument("passo", choices=("baixar", "medir"))
    leitor.add_argument("--pasta", type=Path, default=PASTA, help="pasta dos arquivos das fontes (padrão: dados/referencias)")
    opcoes = leitor.parse_args(argumentos)
    try:
        {"baixar": baixar, "medir": medir}[opcoes.passo](opcoes.pasta)
    except ref.ReferenciaInvalida as erro:
        print(erro, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
