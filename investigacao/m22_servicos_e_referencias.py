"""Medição 22: preço de serviço no Compras.gov.br (CATSER) e nova tentativa com SINAPI e FIPE.

Dois passos:

    python -m investigacao.m22_servicos_e_referencias baixar   # rede: Compras.gov.br, IBGE, Caixa e FIPE
    python -m investigacao.m22_servicos_e_referencias medir    # sem rede, menos de um minuto

As respostas ficam no cache e em `dados/servicos/`, fora do Git. O que já foi pedido não é pedido de novo. São 39 pedidos ao Compras.gov.br,
de um máximo combinado de 40, e nenhum à Receita.

Serviços
--------
Do catálogo vêm todos os serviços e as unidades que cada um aceita. Dos preços, só a primeira página de cada código, até 500 registros, de 25
códigos escolhidos assim, a partir dos itens da medição 3:

- os cinco códigos de serviço com mais itens;
- para cada unidade que não é genérica, o código com mais itens nela;
- seis sorteados entre os que têm preço e não entraram acima;
- cinco de confirmação, sorteados entre os que têm unidade que mede. Eles só foram baixados depois que a regra de comparação de
  `observatorio/servicos.py` estava escrita. O que eles mudaram foi o contrato, que não conhecia o critério "técnica e preço", e não a regra.

A escolha não é uma amostra do acervo, e a página traz os registros que a consulta devolve primeiro, a maioria de 2026. As proporções valem
para o que foi lido.

A régua vem dos materiais: a variação dos grupos de código e unidade que o site já mostra, com os registros das medições 5 e 6. A medição
para se os limites do módulo não forem os que essa conta dá.

SINAPI
------
Duas rotas. A do IBGE é a API de agregados, a mesma do IPCA. A da Caixa é a página e um arquivo mensal. A página de documentação da API do
IBGE, onde se procurou a licença, foi pedida uma vez, à parte: ela recusou o cliente, e o resultado traz as recusas que estão no registro.

FIPE
----
Só GET e só HTTPS. A consulta da tabela usa POST e não foi chamada. O que a página diz sobre o uso dos dados sai da própria página.

O resultado traz contagens, proporções, cabeçalhos e nomes do catálogo. Nada de fornecedor: o passo `medir` para antes de gravar se achar no
texto o nome ou o documento de algum, ou qualquer número no formato de CPF.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import m03_amostra_itens as m03
from investigacao import privacidade as p
from investigacao import texto
from investigacao.amostra import SEMENTE, gerador
from investigacao.coleta import STATUS_DE_REDIRECIONAMENTO, Coletor, DominioForaDoCatalogo, montar_url, transporte_urllib
from investigacao.comum import COMPRAS, PASTA_DADOS, Medicao, em_pasta_versionada, gravar, proporcao
from investigacao.estatistica import MINIMO_PARA_REGRA, arredondar, quantil, razao_finita, resumo
from investigacao.m20_referencias import quartis
from observatorio import gerar, ipca, precos
from observatorio import servicos as s
from observatorio.sancoes import _CPF_NO_TEXTO

PASTA = PASTA_DADOS / "servicos"
CATALOGO = COMPRAS + "/modulo-servico/6_consultarItemServico"
UNIDADES = COMPRAS + "/modulo-servico/7_consultarUndMedidaServico"
PRECO_SERVICO = COMPRAS + "/modulo-pesquisa-preco/3_consultarServico"
PAGINA = 500
MAIS_COMUNS, SORTEADOS, DE_CONFIRMACAO = 5, 6, 5
MINIMO_PARA_A_RAZAO = 3  # registros de cada lado, com quantidade 1 e com mais
GENERICAS = ("UNIDADE", "UND SERVICO TECNICO", "OUTRAS UNIDADES")

IBGE = "https://servicodados.ibge.gov.br/api/v3/agregados"
DOCUMENTACAO_DO_IBGE = "https://servicodados.ibge.gov.br/api/docs/agregados?versao=3"
TABELAS = {2296: "custo por m²", 6586: "custo por m², sem desoneração da folha", 647: "custo por m² por tipo de projeto e padrão",
           2062: "preço mediano por material e serviço"}
CUSTO, INDICE_DO_MATERIAL, MATERIAL, MAO_DE_OBRA = "48", "1193", "2119", "2120"
ULTIMO_MES, ULTIMO_MES_DOS_PRECOS = "202611", "201309"
SAO_PAULO = 35
SERIES = {
    "nacional": f"{IBGE}/2296/periodos/all/variaveis/{CUSTO}|{INDICE_DO_MATERIAL}|{MATERIAL}|{MAO_DE_OBRA}?localidades=N1[all]",
    "por_local": f"{IBGE}/2296/periodos/{ULTIMO_MES}/variaveis/{CUSTO}|{MATERIAL}|{MAO_DE_OBRA}?localidades=N1[all]|N2[all]|N3[all]",
    "projetos": f"{IBGE}/647/periodos/{ULTIMO_MES}/variaveis/51?localidades=N3[{SAO_PAULO}]&classificacao=314[all]|41[all]",
    "precos_por_material": f"{IBGE}/2062/periodos/{ULTIMO_MES_DOS_PRECOS}/variaveis/52?localidades=N3[all]&classificacao=42[all]"}
CLASSES_DE_CONSTRUCAO = range(5600, 5700)  # grupo 56 do catálogo: materiais de construção

CAIXA = "https://www.caixa.gov.br"
PAGINA_DA_FIPE = "https://veiculos.fipe.org.br/"
SCRIPT_DA_FIPE = PAGINA_DA_FIPE + "content/js/modulos/veiculos_function.js?v=20160805"
SONDAS = {
    "página do SINAPI": f"{CAIXA}/poder-publico/modernizacao-gestao/sinapi/Paginas/default.aspx",
    "arquivo mensal do SINAPI": f"{CAIXA}/Downloads/sinapi-relatorios-mensais/SINAPI-2026-10-formato-xlsx.zip",
    "robots.txt da Caixa": f"{CAIXA}/robots.txt",
    "página de veículos no site da FIPE": "https://www.fipe.org.br/pt-br/indices/veiculos/",
    "consulta de veículos da FIPE": PAGINA_DA_FIPE,
    "script da consulta da FIPE": SCRIPT_DA_FIPE,
    "consulta da FIPE por GET": PAGINA_DA_FIPE + "api/veiculos/ConsultarTabelaDeReferencia"}
# Pedidos feitos à mão antes de escrever a medição. `baixar` não os repete e o resultado não os usa, mas eles contam no total.
EXPLORACAO = (
    DOCUMENTACAO_DO_IBGE, f"{IBGE}/2296/periodos/all/variaveis/{CUSTO}|{MATERIAL}|{MAO_DE_OBRA}?localidades=N1[all]", f"{CAIXA}/sinapi",
    "https://www.fipe.org.br/pt-br/home", "https://www.fipe.org.br/robots.txt", PAGINA_DA_FIPE + "robots.txt")


class MedicaoParada(RuntimeError):
    """Algo que não pode ir para o resultado, ou uma conta que não fecha."""


# ---------- o que baixar ----------

def itens_da_medicao_3() -> list[dict]:
    with m03.EXTRATO.open(encoding="utf-8") as linhas:
        return [json.loads(linha) for linha in linhas]


def _mais_frequente(contagem: Counter) -> int:
    return min(contagem, key=lambda codigo: (-contagem[codigo], codigo))


def escolher(itens: list[dict]) -> dict[str, list[int]]:
    """Os códigos de cada parte da escolha, menos os de confirmação, sem repetir código."""
    com_codigo = [item for item in itens if item["tipo"] == "serviço" and item["codigo"] is not None]
    por_codigo = Counter(item["codigo"] for item in com_codigo)
    comuns = sorted(por_codigo, key=lambda codigo: (-por_codigo[codigo], codigo))[:MAIS_COMUNS]
    por_unidade = defaultdict(Counter)
    for item in com_codigo:
        if item["unidade"] and item["unidade"] not in GENERICAS:
            por_unidade[item["unidade"]][item["codigo"]] += 1
    de_unidade = sorted({_mais_frequente(contagem) for contagem in por_unidade.values()} - set(comuns))
    com_preco = {item["codigo"] for item in com_codigo if item["tem_resultado"] and (item["preco"] or 0) > 0}
    resto = sorted(com_preco - {*comuns, *de_unidade})
    sorteio = gerador(SEMENTE, "medição 22", "serviços")
    return {"mais comuns": comuns, "por unidade": de_unidade, "sorteados": sorted(sorteio.sample(resto, min(SORTEADOS, len(resto))))}


def de_confirmacao(itens: list[dict], catalogo: list[dict], unidades: list[dict], ja_lidos: set[int]) -> tuple[list[int], int]:
    """Os cinco de confirmação e o tamanho do universo: ativos no catálogo, vistos na medição 3, com unidade que mede e ainda não lidos."""
    vistos = {item["codigo"] for item in itens if item["tipo"] == "serviço" and item["codigo"] is not None}
    ativos = {servico["codigoServico"] for servico in catalogo if servico["statusServico"]}
    com_medida = {codigo for codigo, aceitas in unidades_por_servico(unidades).items() if any(s.UNIDADES[unidade] for unidade in aceitas)}
    universo = sorted((vistos & ativos & com_medida) - ja_lidos)
    return sorted(gerador(SEMENTE, "medição 22", "confirmação").sample(universo, min(DE_CONFIRMACAO, len(universo)))), len(universo)


def unidades_por_servico(pares: list[dict]) -> dict[int, set[str]]:
    aceitas = defaultdict(set)
    for par in pares:
        unidade = texto.normalizar_unidade(par["nomeUnidadeMedida"])
        if unidade not in s.UNIDADES:
            raise MedicaoParada("O catálogo tem uma unidade que observatorio/servicos.py não conhece")
        aceitas[par["codigoServico"]].add(unidade)
    return dict(aceitas)


def paginas(m: Medicao, base: str, parametros: dict) -> list[dict]:
    registros, pagina = [], 1
    while True:
        corpo = m.json(base, {**parametros, "pagina": pagina})
        registros += corpo["resultado"]
        if pagina >= corpo["totalPaginas"]:
            if len(registros) != corpo["totalRegistros"]:
                raise MedicaoParada("As páginas do catálogo não somam o total que a consulta diz")
            return registros
        pagina += 1


def ler_catalogo(m: Medicao) -> tuple[list[dict], list[dict]]:
    return paginas(m, CATALOGO, {"tamanhoPagina": PAGINA}), paginas(m, UNIDADES, {})


def primeira_pagina(m: Medicao, codigo: int) -> tuple[dict, dict]:
    """A resposta de preços de um código e a consulta, na forma que a série de `servicos.py` guarda."""
    resposta = m.obter(PRECO_SERVICO, {"codigoItemCatalogo": codigo, "pagina": 1, "tamanhoPagina": PAGINA})
    if resposta.status != 200:
        raise MedicaoParada(f"Resposta {resposta.status} na pesquisa de preços do código {codigo}")
    corpo = resposta.json()
    return corpo, {"codigo": codigo, "url": resposta.url, "coletado_em": resposta.coletado_em,
                   "sha256": hashlib.sha256(resposta.corpo).hexdigest(), "registros_na_fonte": corpo["totalRegistros"],
                   "registros_lidos": len(corpo["resultado"])}


def ler_ibge(m: Medicao) -> dict:
    return {"assuntos": m.json(IBGE), "metadados": {tabela: m.json(f"{IBGE}/{tabela}/metadados") for tabela in TABELAS},
            **{nome: m.json(endereco) for nome, endereco in SERIES.items()}}


# ---------- sondas ----------

def sondar(pasta: Path, coletor: Coletor | None = None) -> dict[str, dict]:
    """Uma resposta por endereço de SONDAS, guardada em `sondas.json`. Endereço que já está lá não é pedido de novo.

    Um redirecionamento para fora do catálogo ou para HTTP não é seguido. Dos cabeçalhos ficam só os nomes, e não os valores: um deles é o do
    cookie que a Caixa pede de volta.
    """
    if em_pasta_versionada(pasta):
        raise MedicaoParada("As sondas vão para dados/ ou para fora de qualquer repositório")
    caminho = pasta / "sondas.json"
    feitas = json.loads(caminho.read_text(encoding="utf-8")) if caminho.is_file() else {}
    vistas: dict[str, tuple[int, dict]] = {}
    coletor = coletor or Coletor()
    transporte = coletor.transporte

    def anotando(url, cabecalhos, tempo_limite, metodo="GET", corpo=None):
        status, recebidos, conteudo = transporte(url, cabecalhos, tempo_limite, metodo=metodo, corpo=corpo)
        vistas[url] = status, recebidos
        return status, recebidos, conteudo

    coletor.transporte = anotando
    for nome, endereco in SONDAS.items():
        if nome in feitas:
            continue
        status, cabecalhos, recusa = None, {}, None
        try:
            resposta = coletor.obter(endereco)
            status, cabecalhos = resposta.status, resposta.cabecalhos
        except DominioForaDoCatalogo as erro:
            recusa = str(erro)
        da_rede = vistas.get(endereco)
        if da_rede:
            status, cabecalhos = da_rede
        minusculos = {campo.lower(): valor for campo, valor in cabecalhos.items()}
        destino = minusculos.get("location") if status in STATUS_DE_REDIRECIONAMENTO else None
        feitas[nome] = {"endereco": endereco, "status": status, "redireciona_para": destino, "para_o_proprio_endereco": destino == endereco,
                        "manda_cookie": "set-cookie" in minusculos if da_rede else None, "recusado_pelo_cliente": recusa}
        pasta.mkdir(parents=True, exist_ok=True)
        provisorio = caminho.with_suffix(".tmp")
        try:
            provisorio.write_text(json.dumps(feitas, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
            provisorio.replace(caminho)
        finally:
            provisorio.unlink(missing_ok=True)
    return feitas


def baixar(pasta: Path) -> None:
    m = Medicao()
    catalogo, unidades = ler_catalogo(m)
    itens = itens_da_medicao_3()
    lidos = [codigo for codigos in escolher(itens).values() for codigo in codigos]
    for codigo in [*lidos, *de_confirmacao(itens, catalogo, unidades, set(lidos))[0]]:
        primeira_pagina(m, codigo)
    ler_ibge(m)
    sondar(pasta)
    print(f"{m.respostas} respostas, {m.da_rede} da rede", file=sys.stderr)


# ---------- serviços ----------

def _em_ordem(contagem: Counter, quantos: int | None = None) -> dict:
    ordenados = sorted(contagem.items(), key=lambda par: (-par[1], str(par[0])))
    return {str(chave): valor for chave, valor in ordenados[:quantos]}


def descrever_catalogo(catalogo: list[dict], unidades: list[dict]) -> dict:
    aceitas = unidades_por_servico(unidades)
    ativos = {servico["codigoServico"] for servico in catalogo if servico["statusServico"]}
    com_medida = {codigo for codigo, lista in aceitas.items() if any(s.UNIDADES[unidade] for unidade in lista)}
    so_unidade = sum(1 for lista in aceitas.values() if lista == {"UNIDADE"})
    por_unidade = Counter(unidade for lista in aceitas.values() for unidade in lista)
    return {
        "servicos": len(catalogo), "ativos": len(ativos), "grupos": len({servico["codigoGrupo"] for servico in catalogo}),
        "com_a_classe_informada": sum(1 for servico in catalogo if servico["codigoClasse"]),
        "pares_de_servico_e_unidade": len(unidades), "unidades_distintas": len(por_unidade),
        "servicos_por_unidade": _em_ordem(por_unidade), "servicos_que_so_aceitam_UNIDADE": so_unidade,
        "parcela_que_so_aceita_UNIDADE": proporcao(so_unidade, len(catalogo)),
        "com_alguma_unidade_que_mede": len(com_medida), "parcela_com_unidade_que_mede": proporcao(len(com_medida), len(catalogo)),
        "servicos_sem_unidade": len({servico["codigoServico"] for servico in catalogo} - set(aceitas))}


def descrever_amostra(itens: list[dict]) -> dict:
    """Os serviços entre os itens da medição 3. O resultado daquela medição descreve a amostra e as limitações."""
    servicos = [item for item in itens if item["tipo"] == "serviço"]
    com_codigo = [item for item in servicos if item["codigo"] is not None]
    com_preco = [item for item in com_codigo if item["tem_resultado"] and (item["preco"] or 0) > 0]
    materiais = [item for item in itens if item["tipo"] == "material"]
    return {
        "itens": len(itens), "servicos": len(servicos), "servicos_com_codigo": len(com_codigo),
        "codigos_distintos": len({item["codigo"] for item in com_codigo}), "servicos_com_resultado": sum(item["tem_resultado"] for item in servicos),
        "com_codigo_e_preco": len(com_preco), "codigos_com_preco": len({item["codigo"] for item in com_preco}),
        "unidades": _em_ordem(Counter(item["unidade"] or "vazia" for item in servicos), 15),
        "parcela_em_UNIDADE": proporcao(sum(item["unidade"] == "UNIDADE" for item in servicos), len(servicos)),
        "criterios": _em_ordem(Counter(item["criterio"] for item in servicos)),
        "quantidade_1": {"servicos": proporcao(sum(item["quantidade"] == 1 for item in servicos), len(servicos)),
                         "materiais": proporcao(sum(item["quantidade"] == 1 for item in materiais), len(materiais))}}


def nomes_dos_criterios(m: Medicao) -> dict:
    """O nome que o módulo de contratações dá a cada número de critério, em todas as linhas da medição 3."""
    pares = Counter((linha.get("criterioJulgamentoIdPncp"), linha.get("criterioJulgamentoNome")) for pagina in m03.coletar(m)[3]
                    for linha in pagina["itens"])
    return {f"{numero}: {nome}": quantos for (numero, nome), quantos in sorted(pares.items(), key=lambda par: str(par[0]))}


def _variacao(variacao: s.Variacao) -> dict:
    return {"precos": variacao.precos, "compras": variacao.compras, "mediana": round(variacao.mediana, 2),
            "entre_precos": arredondar(variacao.entre_precos, 2), "entre_compras": arredondar(variacao.entre_compras, 2)}


def _mediana(valores: list[float]) -> float | None:
    return quantil(sorted(valores), 0.5) if valores else None


def descrever_grupos(lidos: list[s.PrecoDeServico]) -> list[dict]:
    """Todos os grupos com 20 preços unitários ou mais, em qualquer unidade: o que a regra deixa entrar e o que ela barra e quanto varia."""
    grupos = defaultdict(list)
    for preco in lidos:
        if preco.criterio == s.PRECO_UNITARIO and preco.preco > 0:
            grupos[preco.unidade].append(preco)
    saida = []
    for unidade, do_grupo in sorted(grupos.items(), key=lambda par: (-len(par[1]), par[0] or "")):
        if len(do_grupo) < MINIMO_PARA_REGRA:
            continue
        com_uma = [preco.preco for preco in do_grupo if preco.quantidade <= 1]
        restantes = [preco for preco in do_grupo if preco.quantidade > 1]
        sem_uma = s.medir_variacao((preco.compra, preco.preco) for preco in restantes) if restantes else None
        mede = unidade is not None and s.UNIDADES[unidade]
        motivo = s.motivo_do_grupo(sem_uma) if sem_uma else s.POUCOS_PRECOS
        faixa = resumo([preco.preco for preco in do_grupo])
        potencia = math.log10(faixa["razao_max_min"]) if faixa["razao_max_min"] else math.log10(faixa["maximo"]) - math.log10(faixa["minimo"])
        saida.append({
            "unidade": unidade or "sem unidade", "a_unidade_mede": mede,
            # Em potência de dez, porque a razão chega a onze algarismos e a varredura a tomaria por um CPF.
            "todos": {**_variacao(s.medir_variacao((preco.compra, preco.preco) for preco in do_grupo)),
                      "maximo_sobre_minimo_em_potencia_de_10": round(potencia, 1)},
            "com_quantidade_maior_que_1": _variacao(sem_uma) if sem_uma else None,
            "com_quantidade_1": {"precos": len(com_uma), "mediana": round(_mediana(com_uma), 2) if com_uma else None},
            # Com as medianas inteiras: arredondada a centavos, a de um minuto de telefone pode virar zero.
            "mediana_com_quantidade_1_sobre_a_dos_outros": arredondar(razao_finita(_mediana(com_uma), sem_uma.mediana), 1)
            if min(len(com_uma), len(restantes)) >= MINIMO_PARA_A_RAZAO else None,
            "motivo": motivo if mede else s.UNIDADE_QUE_NAO_MEDE if unidade else s.SEM_UNIDADE, "motivo_sem_olhar_a_unidade": motivo})
    return saida


def descrever_codigo(corpo: dict, codigo: int, parte: str, nome: str) -> dict:
    registros = corpo["resultado"]
    lidos = [s.normalizar(registro) for registro in registros]
    unitarios = [preco for preco in lidos if preco.criterio == s.PRECO_UNITARIO and preco.preco > 0]
    return {
        "codigo": codigo, "nome_no_catalogo": " ".join(nome.split()), "parte": parte, "registros_na_fonte": corpo["totalRegistros"],
        "registros_lidos": len(lidos), "compras": len({preco.compra for preco in lidos}),
        "datas": [min(preco.data for preco in lidos), max(preco.data for preco in lidos)] if lidos else None,
        "por_criterio": _em_ordem(Counter(preco.criterio for preco in lidos)),
        "por_unidade": _em_ordem(Counter(preco.unidade or "sem unidade" for preco in lidos)),
        "quantidade_1_entre_os_de_preco_unitario": proporcao(sum(preco.quantidade <= 1 for preco in unitarios), len(unitarios)),
        "fornecedores_pela_classe": _em_ordem(contar_classes(registros)[0]),
        "entram_na_comparacao": sum(1 for preco in lidos if s.motivo_de_fora(preco) is None), "grupos": descrever_grupos(lidos)}


def resumir_grupos(codigos: list[dict]) -> dict:
    grupos = [grupo for codigo in codigos for grupo in codigo["grupos"]]
    que_medem = [grupo for grupo in grupos if grupo["a_unidade_mede"]]
    outros = [grupo for grupo in grupos if not grupo["a_unidade_mede"]]
    vezes = [grupo["mediana_com_quantidade_1_sobre_a_dos_outros"] for grupo in que_medem]
    return {
        "codigos": len(codigos), "grupos_com_20_precos_ou_mais": len(grupos), "grupos_em_unidade_que_mede": len(que_medem),
        "por_motivo": _em_ordem(Counter(grupo["motivo"] or "comparável" for grupo in grupos)),
        "codigos_com_grupo_comparavel": [codigo["codigo"] for codigo in codigos if any(grupo["motivo"] is None for grupo in codigo["grupos"])],
        "entre_precos_onde_a_unidade_mede": quartis([grupo["todos"]["entre_precos"] for grupo in que_medem], 2),
        "entre_precos_onde_nao_mede": quartis([grupo["todos"]["entre_precos"] for grupo in outros], 2),
        "onde_nao_mede_passariam_sem_olhar_a_unidade": sum(1 for grupo in outros if grupo["motivo_sem_olhar_a_unidade"] is None),
        "mediana_com_quantidade_1_sobre_a_dos_outros": sorted(razao for razao in vezes if razao is not None)}


def medir_materiais(linhas: list[dict]) -> dict:
    """A régua: quanto variam os grupos de materiais que o site mostra. Para se os limites de `servicos.py` não forem os daqui."""
    dados = resumir_materiais(linhas)
    if not dados["entre_precos"] or not dados["entre_compras"]:
        raise MedicaoParada("Nenhum grupo de materiais com preços e compras suficientes")
    if (dados["entre_precos"]["q3"], dados["entre_compras"]["q3"]) != (s.VARIACAO_MAXIMA_ENTRE_PRECOS, s.VARIACAO_MAXIMA_ENTRE_COMPRAS):
        raise MedicaoParada("Os limites de variação de observatorio/servicos.py não são os que os materiais dão")
    return dados


def resumir_materiais(linhas: list[dict]) -> dict:
    """Mede a variação de outra carga sem alterar os limites usados para contar os grupos que passam."""
    comparaveis = [linha for linha in linhas if precos.comparavel(linha)]
    variacoes = [s.medir_variacao((linha["compra"], linha["preco"]) for linha in grupo) for grupo in precos.por_grupo(comparaveis).values()
                 if len(grupo) >= MINIMO_PARA_REGRA]
    com_minimo = [variacao for variacao in variacoes if s.tem_o_minimo(variacao)]
    entre_precos = quartis([variacao.entre_precos for variacao in com_minimo], 2)
    entre_compras = quartis([variacao.entre_compras for variacao in com_minimo], 2)
    passam = sum(1 for variacao in com_minimo if s.motivo_do_grupo(variacao) is None)
    com_uma = sum(linha["quantidade"] == 1 for linha in comparaveis)
    return {"precos": len(comparaveis), "parcela_com_quantidade_1": proporcao(com_uma, len(comparaveis)),
            "grupos_com_20_precos_ou_mais": len(variacoes), "grupos_com_10_compras_tambem": len(com_minimo), "entre_precos": entre_precos,
            "entre_compras": entre_compras, "passam_na_mesma_regra": passam, "parcela_que_passa": proporcao(passam, len(com_minimo))}


def contar_classes(registros: list[dict]) -> tuple[Counter, float | None]:
    """Registros por classe de fornecedor e a parcela de pessoa física ou empresário individual, pelo que o documento e a razão social dizem."""
    classes = Counter(p.classificar_fornecedor(registro["niFornecedor"], registro["nomeFornecedor"]) for registro in registros)
    return classes, proporcao(classes[p.PESSOA_FISICA] + classes[p.MEI], len(registros))


def medir_servicos(m: Medicao, pasta: Path, itens: list[dict], linhas_de_material: list[dict]) -> tuple[dict, list[dict]]:
    catalogo, unidades = ler_catalogo(m)
    nome_de = {servico["codigoServico"]: servico["nomeServico"] for servico in catalogo}
    partes = escolher(itens)
    confirmacao, universo = de_confirmacao(itens, catalogo, unidades, {codigo for codigos in partes.values() for codigo in codigos})
    partes = {**partes, "confirmação": confirmacao}
    codigos, registros, consultas = [], [], []
    for parte, da_parte in partes.items():
        for codigo in da_parte:
            corpo, consulta = primeira_pagina(m, codigo)
            codigos.append(descrever_codigo(corpo, codigo, parte, nome_de[codigo]))
            registros += corpo["resultado"]
            consultas.append(consulta)
    lidos = [s.normalizar(registro) for registro in registros]
    serie = s.montar(lidos, consultas)
    destino = pasta / "servicos.json"
    s.salvar(serie, destino)
    if s.carregar(destino) != serie:
        raise MedicaoParada("A série gravada não é a que foi lida")
    comparaveis = [[grupo.codigo, grupo.unidade] for grupo in s.avaliar(lidos) if grupo.motivo is None]
    if comparaveis != sorted([codigo["codigo"], grupo["unidade"]] for codigo in codigos for grupo in codigo["grupos"] if grupo["motivo"] is None):
        raise MedicaoParada("A descrição dos grupos e a regra de observatorio/servicos.py não dão os mesmos grupos comparáveis")
    na_fonte = sum(consulta["registros_na_fonte"] for consulta in consultas)
    classes, de_uma_pessoa = contar_classes(registros)
    return {
        "catalogo": descrever_catalogo(catalogo, unidades), "itens_da_medicao_3": descrever_amostra(itens),
        "nomes_dos_criterios_no_modulo_de_contratacoes": nomes_dos_criterios(m),
        "regra": {"minimo_de_precos": MINIMO_PARA_REGRA, "minimo_de_compras": s.MINIMO_DE_COMPRAS,
                  "variacao_maxima_entre_precos": s.VARIACAO_MAXIMA_ENTRE_PRECOS, "variacao_maxima_entre_compras": s.VARIACAO_MAXIMA_ENTRE_COMPRAS},
        "regua_dos_materiais": medir_materiais(linhas_de_material),
        "lidos": {
            "codigos": len(codigos), "universo_da_confirmacao": universo, "registros": len(lidos), "registros_na_fonte": na_fonte,
            "paginas_de_500_para_ler_tudo": sum(-(-consulta["registros_na_fonte"] // PAGINA) for consulta in consultas),
            "por_ano": dict(sorted(Counter(preco.data[:4] for preco in lidos).items())),
            "por_criterio": _em_ordem(Counter(preco.criterio for preco in lidos)),
            "por_codigo_do_criterio": _em_ordem(Counter(registro["criterioJulgamento"].strip() or "vazio" for registro in registros)),
            "fora_da_comparacao": _em_ordem(Counter(s.motivo_de_fora(preco) or "entra" for preco in lidos)),
            "fornecedores_pela_classe": _em_ordem(classes), "parcela_de_pessoa_fisica_ou_empresario_individual": de_uma_pessoa,
            "registros_com_numero_no_formato_de_cpf_no_texto": {
                campo: sum(1 for registro in registros if _CPF_NO_TEXTO.search(registro[campo] or ""))
                for campo in ("objetoCompra", "descricaoDetalhadaItem", "descricaoItem")}},
        "grupos_comparaveis": comparaveis,
        "primeiros_20": resumir_grupos([codigo for codigo in codigos if codigo["parte"] != "confirmação"]),
        "confirmacao": resumir_grupos([codigo for codigo in codigos if codigo["parte"] == "confirmação"]),
        "codigos": codigos}, registros


# ---------- SINAPI no IBGE ----------

_NUMERO = re.compile(r"[0-9]+(?:\.[0-9]+)?")
SEM_VALOR = ("...", "..", "-", "X")  # as marcas do IBGE para valor não disponível, não aplicável, zero que não é arredondamento e omitido


def ler_agregado(corpo, variaveis: dict[str, str]) -> dict[str, list[tuple[str, tuple[str, ...], dict[str, float | None]]]]:
    """As séries de uma resposta da API de agregados: por variável, uma lista de (local, categorias, valor por mês).

    `variaveis` diz o id e a unidade esperados. Qualquer coisa fora do formato para a leitura; as marcas de SEM_VALOR viram None.
    """
    try:
        if {variavel["id"]: variavel["unidade"] for variavel in corpo} != variaveis or len(corpo) != len(variaveis):
            raise ValueError
        saida = {}
        for variavel in corpo:
            series = saida[variavel["id"]] = []
            for resultado in variavel["resultados"]:
                categorias = tuple(nome for classificacao in resultado["classificacoes"] for nome in classificacao["categoria"].values())
                for serie in resultado["series"]:
                    valores = {}
                    for mes, valor in serie["serie"].items():
                        if not re.fullmatch(r"[0-9]{4}(?:0[1-9]|1[0-2])", mes) or not isinstance(valor, str) \
                                or not (valor in SEM_VALOR or _NUMERO.fullmatch(valor)):
                            raise ValueError
                        valores[mes] = None if valor in SEM_VALOR else float(valor)
                    series.append((serie["localidade"]["nivel"]["id"] + ":" + serie["localidade"]["nome"], categorias, valores))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise MedicaoParada("A resposta do IBGE não tem o formato, a variável ou a unidade esperada") from None
    return saida


def _com_valor(serie: dict[str, float | None]) -> dict[str, float]:
    return {mes: valor for mes, valor in serie.items() if valor is not None}


def _uma(series: list) -> dict[str, float]:
    (_, _, valores), = series
    return _com_valor(valores)


def _ha_anos(mes: str, anos: int) -> str:
    return f"{int(mes[:4]) - anos}{mes[4:]}"


def _subiu(serie: dict[str, float], de: str, ate: str) -> float:
    return round(100 * (serie[ate] / serie[de] - 1), 1)


def descrever_ibge(respostas: dict, linhas_de_material: list[dict], serie_do_ipca: dict[str, float]) -> dict:
    reais = {CUSTO: "Reais", MATERIAL: "Reais", MAO_DE_OBRA: "Reais"}
    do_sinapi = next(assunto for assunto in respostas["assuntos"] if assunto["id"] == "SI")
    # Na consulta da série inteira, a API devolve a unidade vazia. Ela vem dos metadados, e o último mês é conferido com a resposta em reais.
    nacional = {variavel: _uma(series) for variavel, series in ler_agregado(
        respostas["nacional"], dict.fromkeys((*reais, INDICE_DO_MATERIAL), "")).items()}
    meses = sorted(nacional[CUSTO])
    soma = max(abs(nacional[CUSTO][mes] - nacional[MATERIAL][mes] - nacional[MAO_DE_OBRA][mes]) for mes in meses)
    por_local = ler_agregado(respostas["por_local"], reais)[CUSTO]
    do_brasil = next(valores[ULTIMO_MES] for local, _, valores in por_local if local == "N1:Brasil")
    if do_brasil != nacional[CUSTO][ULTIMO_MES]:
        raise MedicaoParada("O custo do Brasil não é o mesmo nas duas consultas ao IBGE")
    das_ufs = {local: valores[ULTIMO_MES] for local, _, valores in por_local if local.startswith("N3:")}
    projetos = [valores[ULTIMO_MES] for _, _, valores in ler_agregado(respostas["projetos"], {"51": "Reais"})["51"]]
    com_projeto = [valor for valor in projetos if valor is not None]
    por_material = ler_agregado(respostas["precos_por_material"], {"52": "Reais"})["52"]

    # O que trocar o IPCA pelo índice de materiais mudaria na correção das compras de material de construção que estão no cache.
    construcao = [linha for linha in linhas_de_material if linha["classe"] in CLASSES_DE_CONSTRUCAO]
    inflacao, material = {mes.replace("-", ""): valor for mes, valor in serie_do_ipca.items()}, nacional[INDICE_DO_MATERIAL]
    diferenca = []
    for linha in construcao:
        mes = (linha["data"] or "")[:7].replace("-", "")
        if precos.comparavel(linha) and mes in inflacao and mes in material:
            diferenca.append((material[ULTIMO_MES] / material[mes]) / (inflacao[ULTIMO_MES] / inflacao[mes]))
    return {
        "tabelas_do_sinapi": {str(tabela["id"]): tabela["nome"] for tabela in do_sinapi["agregados"]},
        "metadados": {str(tabela): {
            "o_que_e": TABELAS[tabela], "frequencia": dados["periodicidade"]["frequencia"], "inicio": dados["periodicidade"]["inicio"],
            "fim": dados["periodicidade"]["fim"], "niveis": dados["nivelTerritorial"]["Administrativo"],
            "unidades": sorted({variavel["unidade"] for variavel in dados["variaveis"]}),
            "categorias": {classificacao["nome"]: len(classificacao["categorias"]) for classificacao in dados["classificacoes"]}}
            for tabela, dados in respostas["metadados"].items()},
        "serie_nacional": {
            "meses_com_valor_em_reais": len(meses), "primeiro": meses[0], "ultimo": meses[-1],
            "meses_com_indice_de_material": len(material), "primeiro_do_indice": min(material),
            "maior_diferenca_entre_o_custo_e_a_soma_das_partes": round(soma, 2),
            "ultimo_valor": {"custo": nacional[CUSTO][ULTIMO_MES], "material": nacional[MATERIAL][ULTIMO_MES],
                             "mao_de_obra": nacional[MAO_DE_OBRA][ULTIMO_MES]}},
        "por_uf_no_ultimo_mes": {"ufs": len(das_ufs), "menor": min(das_ufs.items(), key=lambda par: par[1]),
                                 "maior": max(das_ufs.items(), key=lambda par: par[1])},
        "projetos_em_sao_paulo": {"combinacoes_de_projeto_e_padrao": len(projetos), "com_valor": len(com_projeto),
                                  "menor": min(com_projeto), "maior": max(com_projeto)},
        "precos_por_material": {"ultimo_mes": ULTIMO_MES_DOS_PRECOS, "materiais_e_servicos": len({categorias for _, categorias, _ in por_material}),
                                "ufs": len({local for local, _, _ in por_material}),
                                "valores": sum(1 for _, _, valores in por_material if valores[ULTIMO_MES_DOS_PRECOS] is not None)},
        "compras_de_material_de_construcao_no_cache": {
            "registros": len(construcao), "codigos": len({linha["codigo"] for linha in construcao}),
            "por_material": _em_ordem(Counter(linha["nome_do_pdm"] for linha in construcao)),
            "por_unidade": _em_ordem(Counter(linha["unidade"] for linha in construcao))},
        "alta_acumulada_em_por_cento_ate_o_ultimo_mes": {
            f"{anos} anos" if anos > 1 else "1 ano": {
                "material_do_sinapi": _subiu(material, _ha_anos(ULTIMO_MES, anos), ULTIMO_MES),
                "ipca": _subiu(inflacao, _ha_anos(ULTIMO_MES, anos), ULTIMO_MES)} for anos in (1, 2, 3, 5, 7)},
        "correcao_pelo_material_sobre_a_correcao_pelo_ipca": {
            "o_que_e": "por compra de material de construção no cache: 1,10 quer dizer preço corrigido 10% maior",
            **(quartis(diferenca, 3) or {}), "com_mais_de_5_por_cento_de_diferenca": sum(1 for razao in diferenca if abs(razao - 1) > 0.05)}}


# ---------- FIPE ----------

def descrever_fipe(pagina: str, script: str) -> dict:
    """O que a página da consulta diz sobre o uso dos dados e como ela consulta. Separa o que o visitante vê do que está comentado no HTML."""
    visivel, comentado = re.sub(r"<!--.*?-->", " ", pagina, flags=re.S), " ".join(re.findall(r"<!--(.*?)-->", pagina, re.S))

    def tem(desenho: str, onde: str) -> bool:
        return re.search(desenho, " ".join(re.sub(r"<[^>]+>", " ", onde).split()), re.I) is not None

    sem_api = r"N[ÃA]O disponibilizamos servi[çc]o de API"
    chamada = script.partition("function crossDomainAjax")[2]
    sem_comentario = "\n".join(linha for linha in chamada.splitlines() if not linha.strip().startswith("//"))
    metodos = {metodo.upper() for metodo in re.findall(r"type\s*:\s*['\"](\w+)['\"]", sem_comentario)}
    return {
        "a_pagina_oferece_a_tabela_completa_por_contrato": tem(r"interessados em contratar a Tabela Fipe completa", visivel),
        "todos_os_direitos_reservados": tem(r"todos os direitos reservados", visivel),
        "menciona_licenca_aberta": tem(r"creative commons|dados abertos|licen[çc]a", visivel),
        "aviso_de_que_nao_ha_api_nem_download": "visível" if tem(sem_api, visivel) else "no HTML, em comentário" if tem(sem_api, comentado)
                                                else "não achado",
        "carrega_recaptcha": "google.com/recaptcha" in visivel, "metodo_da_consulta": sorted(metodos)}


# ---------- medição ----------

def pedidos_desta_medicao(coletor: Coletor, usados: set[str]) -> dict:
    """Pedidos de rede por domínio desde a primeira página do catálogo de serviços, com as novas tentativas e os de EXPLORACAO.

    O registro é um só para a investigação inteira, então a conta é pelos endereços: os que a medição leu, as sondas e a exploração. Não importa
    se a coleta foi feita de uma vez. A Caixa e a página de veículos da FIPE não ficam no cache: se outra medição as pedir, entram na conta.
    """
    registro = coletor.pasta / "_registro.jsonl"
    linhas = [json.loads(linha) for linha in registro.read_text(encoding="utf-8").splitlines()]
    primeiro = montar_url(CATALOGO, {"pagina": 1, "tamanhoPagina": PAGINA})
    inicio = next((posicao for posicao, linha in enumerate(linhas) if linha["url"] == primeiro), len(linhas))
    enderecos = {*usados, *SONDAS.values(), *EXPLORACAO}
    da_medicao = [linha for linha in linhas[inicio:] if linha["url"] in enderecos]
    if not {primeiro, *SERIES.values(), *SONDAS.values()} <= {linha["url"] for linha in da_medicao}:
        raise MedicaoParada("O registro de chamadas não tem todos os pedidos desta medição: rode o passo baixar")
    por_dominio = defaultdict(Counter)
    for linha in da_medicao:
        por_dominio[linha["dominio"]][str(linha["status"])] += 1
    return {"de": da_medicao[0]["quando"], "ate": da_medicao[-1]["quando"],
            "por_dominio_e_status": {dominio: dict(sorted(status.items())) for dominio, status in sorted(por_dominio.items())},
            "de_exploracao": sum(1 for linha in da_medicao if linha["url"] in EXPLORACAO),
            "total_da_investigacao_por_dominio": {dominio: coletor.orcamento()[dominio]["requisicoes"] for dominio in sorted(por_dominio)},
            "recusas_da_documentacao_do_ibge": sum(1 for linha in da_medicao if linha["url"] == DOCUMENTACAO_DO_IBGE and linha["status"] == 403)}


def conferir_antes_de_gravar(conteudo: str, registros: list[dict]) -> None:
    """Para se o texto trouxer número no formato de CPF, ou nome ou documento de algum fornecedor dos registros."""
    if _CPF_NO_TEXTO.search(conteudo):
        raise MedicaoParada("O resultado traria um número no formato de CPF; nada foi gravado")
    m16.conferir_sem_identificadores(conteudo, m16.agrupar_fornecedores(dict(enumerate(registros))))


def medir(pasta: Path) -> None:
    m = m16.medicao_sem_rede()
    caminho_das_sondas = pasta / "sondas.json"
    sondas = json.loads(caminho_das_sondas.read_text(encoding="utf-8")) if caminho_das_sondas.is_file() else {}
    if set(sondas) != set(SONDAS):
        raise MedicaoParada("Faltam sondas: rode o passo baixar")
    itens = itens_da_medicao_3()
    carga, _, _ = gerar.entrada(sem_cadastro=True)
    de_material = precos.juntar(carga.lotes)["registros"]
    linhas = precos.tratar(de_material)
    servicos, registros = medir_servicos(m, pasta, itens, linhas)
    servicos["regua_dos_materiais"]["parcela_de_pessoa_fisica_ou_empresario_individual"] = contar_classes(list(de_material.values()))[1]
    respostas = ler_ibge(m)
    serie_do_ipca = ipca.ler_resposta(m.obter(ipca.ENDERECO).corpo)
    conteudo = {
        "tipo": "contagem do catálogo inteiro; primeira página de preços de códigos escolhidos; sondagem de acesso às outras fontes",
        "pedidos_de_rede": pedidos_desta_medicao(m.coletor, m.urls),
        "servicos": servicos,
        "sinapi": {"ibge": descrever_ibge(respostas, linhas, serie_do_ipca),
                   "caixa": {nome: sondas[nome] for nome in SONDAS if CAIXA in SONDAS[nome]}},
        "fipe": {"sondas": {nome: sondas[nome] for nome in SONDAS if "fipe.org.br" in SONDAS[nome]},
                 **descrever_fipe(m.obter(PAGINA_DA_FIPE).texto(), m.obter(SCRIPT_DA_FIPE).texto())},
        "ressalvas": [
            "Os códigos de serviço foram escolhidos, não sorteados do acervo, e só a primeira página de cada um foi lida.",
            "Passar na regra de comparação não garante que os serviços sejam iguais: o código de serviço é largo.",
            "A classe do fornecedor é a que o documento e a razão social permitem dizer, sem o cadastro da Receita.",
            "O arquivo mensal do SINAPI foi pedido pelo endereço que a Caixa costuma usar; como nada do domínio responde, ele não foi confirmado.",
            "A licença dos dados do IBGE não foi confirmada: a página de documentação da API recusou o cliente."]}
    conferir_antes_de_gravar(json.dumps(conteudo, ensure_ascii=False), [*registros, *de_material.values()])
    gravar("m22_servicos_e_referencias", __doc__.splitlines()[0], m, conteudo)


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m investigacao.m22_servicos_e_referencias", description=__doc__.splitlines()[0])
    leitor.add_argument("passo", choices=("baixar", "medir"))
    leitor.add_argument("--pasta", type=Path, default=PASTA, help="pasta das sondas e da série de serviços (padrão: dados/servicos)")
    opcoes = leitor.parse_args(argumentos)
    try:
        {"baixar": baixar, "medir": medir}[opcoes.passo](opcoes.pasta)
    except (MedicaoParada, m16.MedicaoInterrompida, s.ServicoInvalido) as erro:
        print(erro, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
