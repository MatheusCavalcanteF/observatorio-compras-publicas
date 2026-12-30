"""Prova de conceito local da página de um item (códigos 462824 e 619112).

Gera, em build/prova/ (fora do Git), uma página HTML e um CSV por código, a partir das
respostas da pesquisa de preços já guardadas no cache. Não é o site: serve para testar,
com dado real, mediana e quartis por unidade, distribuição, evolução no tempo, UF,
valores atípicos, link para a compra, mascaramento de fornecedor e escape de texto.
Só compras com critério de julgamento confirmado como preço unitário entram nas estatísticas. As
julgadas por maior desconto e as de critério não confirmado aparecem na lista e no CSV, com selo.

Todo texto vindo da fonte passa por `escapar_html`; o CSV passa por `gerar_csv`. A página
não carrega nada de fora: um CSS e um script locais, com política de conteúdo restrita.

Rodar: python -m investigacao.m09_prova_de_conceito
Ver:   python -m http.server 8000 --directory build/prova
"""
from __future__ import annotations

import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

from investigacao import estatistica, privacidade
from investigacao.comum import Medicao, gravar
from investigacao.m05_precos import (CODIGOS_DA_PROVA, MAIOR_DESCONTO, NAO_CONFIRMADO, PRECO_UNITARIO, baixar_precos,
                                     classe_do_criterio, codigo_do_criterio, unidade_de)
from investigacao.texto import escapar_html as e
from investigacao.texto import gerar_csv, url_segura

SAIDA = Path(__file__).resolve().parent.parent / "build" / "prova"
DOMINIO_DA_COMPRA = "cnetmobile.estaleiro.serpro.gov.br"
LINHAS_NA_TABELA = 200
MINIMO_POR_MES = 5
ESFERAS = {"F": "Federal", "E": "Estadual", "M": "Municipal", "D": "Distrital"}
FONTE = "Compras.gov.br, dados abertos, módulo de pesquisa de preços"


def link_da_compra(registro: dict) -> str | None:
    """Página pública da compra no Compras.gov.br. O identificador tem de ser só dígitos."""
    identificador = str(registro.get("idCompraItem") or "")[:-5]
    if not identificador.isdigit() or len(identificador) != 17:
        return None
    endereco = f"https://{DOMINIO_DA_COMPRA}/comprasnet-web/public/compras/acompanhamento-compra?compra={identificador}"
    return url_segura(endereco, (DOMINIO_DA_COMPRA,))


def preparar(registros: list[dict]) -> list[dict]:
    """Uma linha por item de compra, já com unidade, fornecedor exibível e marcação de valor atípico."""
    por_item = {}
    for registro in registros:
        codigo_do_criterio(registro)  # contrato: critério fora da lista interrompe aqui, antes de escolher a linha
        chave = registro.get("idCompraItem") or id(registro)
        atual = por_item.get(chave)
        if atual is None or (registro.get("dataHoraAtualizacaoItem") or "") > (atual.get("dataHoraAtualizacaoItem") or ""):
            por_item[chave] = registro
    linhas = []
    for registro in por_item.values():
        preco = registro.get("precoUnitario")
        if not preco or preco <= 0:
            continue
        linhas.append({
            "data": registro.get("dataCompra") or "", "preco": float(preco), "quantidade": registro.get("quantidade"),
            "unidade": unidade_de(registro), "uf": registro.get("estado") or "", "municipio": registro.get("municipio") or "",
            "orgao": registro.get("nomeUasg") or "", "esfera": ESFERAS.get(registro.get("esfera"), "Não informada"),
            "marca": registro.get("marca") or "", "descricao": registro.get("descricaoDetalhadaItem") or "",
            "criterio": classe_do_criterio(registro),
            "fornecedor": privacidade.fornecedor_publico(registro.get("niFornecedor"), registro.get("nomeFornecedor")),
            "link": link_da_compra(registro),
        })
    grupos = defaultdict(list)
    for linha in comparaveis(linhas):
        grupos[linha["unidade"]].append(linha["preco"])
    limites = {unidade: estatistica.limites_de_valor_atipico(precos) for unidade, precos in grupos.items()}
    for linha in linhas:
        # None quando a regra não se aplica: critério que não é preço unitário ou grupo com poucos preços.
        faixa = limites[linha["unidade"]] if linha["criterio"] == PRECO_UNITARIO else None
        linha["atipico"] = None if faixa is None else estatistica.e_valor_atipico(linha["preco"], faixa)
    return sorted(linhas, key=lambda linha: linha["data"], reverse=True)


def comparaveis(linhas: list[dict]) -> list[dict]:
    """Linhas que entram nas estatísticas: só critério confirmado como preço unitário. Maior desconto fica
    fora porque o campo pode trazer um valor que não é unitário; critério não confirmado, porque não se
    sabe. As duas continuam na lista e no CSV."""
    return [linha for linha in linhas if linha["criterio"] == PRECO_UNITARIO]


_SOBRESCRITO = str.maketrans("-0123456789", "⁻⁰¹²³⁴⁵⁶⁷⁸⁹")


def _mantissa_e_potencia(valor: float, casas: int = 2) -> tuple[str, str]:
    mantissa, expoente = f"{valor:.{casas}e}".split("e")
    return mantissa.replace(".", ","), "10" + str(int(expoente)).translate(_SOBRESCRITO)


def reais(valor: float, casas_a_mais: int = 0) -> str:
    """Duas casas, ou quatro abaixo de R$ 1. Um valor positivo nunca aparece como zero: o que quatro casas zeram sai com
    seis. Vai em potência de dez o que seis zeram e o que passa de mil trilhões, em que o float já não guarda centavos."""
    if valor >= 1e15 or (valor > 0 and not round(valor, 6)):
        return "R$ " + " × ".join(_mantissa_e_potencia(valor, 2 + casas_a_mais))
    casas = 2 if valor >= 1 else 4 if round(valor, 4) or not valor else 6
    texto = f"{valor:,.{casas + casas_a_mais}f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return f"R$ {texto}"


def rotulos_distintos(valores: list[float], formatar=reais) -> list[str]:
    """O texto de cada limite das barras. Só os que ficariam iguais, sendo valores diferentes, ganham casas até se distinguir.

    A cada casa a mais, todos os textos são comparados de novo: o que saiu de um grupo pode ficar igual ao de outro.
    """
    textos, casas = {valor: formatar(valor) for valor in valores}, Counter()
    while len(set(textos.values())) < len(textos):
        vezes = Counter(textos.values())
        for valor in [valor for valor, texto in textos.items() if vezes[texto] > 1]:
            casas[valor] += 1
            textos[valor] = formatar(valor, casas[valor])
    return [textos[valor] for valor in valores]


def potencia_no_eixo(valor: float) -> str | None:
    """O rótulo curto de um valor que não cabe à esquerda do gráfico, de cem milhões em diante ou zerado por seis casas."""
    if valor < 1e8 and (valor <= 0 or round(valor, 6)):
        return None
    mantissa, potencia = _mantissa_e_potencia(valor)
    return f"{mantissa.rstrip('0').rstrip(',')}×{potencia}"


def inteiro(valor) -> str:
    return f"{int(valor):,}".replace(",", ".")


def texto_da_faixa(limites) -> str:
    """O começo da frase que explica a regra. O limite que não cabe em reais (None) não aparece."""
    if not limites:
        return "Há poucos preços nesta unidade para aplicar a regra"
    lados = [f"{lado} de {reais(limite)}" for lado, limite in zip(("abaixo", "acima"), limites) if limite is not None]
    texto = " ou ".join(lados) or "além dos limites da regra, que aqui não cabem em reais"
    return texto[0].upper() + texto[1:]


def nome_do_fornecedor(fornecedor: dict) -> str:
    return fornecedor["nome"] if fornecedor["classe"] == privacidade.PESSOA_JURIDICA else fornecedor["classe"]


# ---------- gráficos em SVG, sem biblioteca ----------

def histograma(linhas: list[dict], limites) -> str:
    """Distribuição dos preços em escala de proporção, com mediana e quartis marcados."""
    precos = sorted(linha["preco"] for linha in linhas)
    resumo = estatistica.resumo(precos)
    # Faixa do eixo: cobre os limites da regra e um pouco além; o que passa disso vai para as pontas.
    baixo, alto = estatistica.extremos_do_eixo(precos, limites)
    amplitude = math.log(alto) - math.log(baixo)
    if amplitude <= 0:  # preços iguais, ou tão próximos que têm o mesmo logaritmo
        baixo, alto = precos[0] * 0.9, min(precos[-1] * 1.1, sys.float_info.max)
        amplitude = math.log(alto) - math.log(baixo)
    faixas = 28 if amplitude else 27  # sem amplitude, a barra do meio fica no centro, com a mediana
    cortes = estatistica.limites_das_faixas(baixo, alto, faixas)
    contagem = [[0, 0] for _ in range(faixas)]
    for linha in linhas:
        indice = estatistica.faixa_do_preco(linha["preco"], cortes) if amplitude else faixas // 2
        contagem[indice][1 if linha["atipico"] else 0] += 1
    largura, altura, esquerda, base, topo = 720, 260, 44, 210, 24
    area = largura - esquerda - 12
    maior = max(sum(par) for par in contagem) or 1

    def x(preco: float) -> float:
        # Os menores floats não têm vizinho a 10%: o eixo fica num ponto só, e tudo vai para o meio.
        return esquerda + ((math.log(preco) - math.log(baixo)) / amplitude if amplitude else 0.5) * area

    partes = [f'<svg viewBox="0 0 {largura} {altura}" role="img" aria-labelledby="t-hist d-hist" class="grafico">',
              '<title id="t-hist">Distribuição dos preços unitários</title>',
              f'<desc id="d-hist">Histograma de {len(precos)} preços. Mediana {e(reais(resumo["mediana"]))}; '
              f'metade dos preços entre {e(reais(resumo["q1"]))} e {e(reais(resumo["q3"]))}. '
              'A tabela abaixo traz os mesmos números.</desc>']
    for fracao in (0.5, 1.0):
        y = base - (base - topo) * fracao
        partes.append(f'<line class="grade" x1="{esquerda}" x2="{largura - 12}" y1="{y:.1f}" y2="{y:.1f}"/>'
                      f'<text class="eixo" x="{esquerda - 6}" y="{y + 4:.1f}" text-anchor="end">{round(maior * fracao)}</text>')
    largura_barra, rotulos = area / faixas, rotulos_distintos(cortes)
    for indice, (comuns, atipicos) in enumerate(contagem):
        deslocamento = 0.0
        for quantidade, classe, rotulo in ((comuns, "barra", "dentro da faixa"), (atipicos, "barra atipica", "valores atípicos")):
            if not quantidade:
                continue
            h = (base - topo) * quantidade / maior
            partes.append(
                f'<rect class="{classe}" x="{esquerda + indice * largura_barra + 1:.1f}" y="{base - deslocamento - h:.1f}" '
                f'width="{largura_barra - 2:.1f}" height="{max(h - (2 if deslocamento else 0), 1):.1f}" rx="2">'
                f'<title>{e(rotulos[indice])} a {e(rotulos[indice + 1])}: {quantidade} preços, {rotulo}</title></rect>')
            deslocamento += h
    partes.append(f'<line class="base" x1="{esquerda}" x2="{largura - 12}" y1="{base}" y2="{base}"/>')
    for nome, valor in (("Q1", resumo["q1"]), ("mediana", resumo["mediana"]), ("Q3", resumo["q3"])):
        if baixo <= valor <= alto:
            classe = "marca forte" if nome == "mediana" else "marca"
            partes.append(f'<line class="{classe}" x1="{x(valor):.1f}" x2="{x(valor):.1f}" y1="{topo - 6}" y2="{base}"/>')
    partes.append(f'<text class="rotulo" x="{x(resumo["mediana"]):.1f}" y="{topo - 10}" text-anchor="middle">'
                  f'mediana {e(reais(resumo["mediana"]))}</text>')
    for valor, ancora in ((baixo, "start"), (cortes[faixas // 2], "middle"), (alto, "end")):
        partes.append(f'<text class="eixo" x="{x(valor):.1f}" y="{base + 18}" text-anchor="{ancora}">{e(reais(valor))}</text>')
    partes.append(f'<text class="eixo" x="{esquerda}" y="{altura - 6}">preço unitário, em escala de proporção; '
                  'as barras das pontas juntam o que fica além do eixo</text></svg>')
    return "".join(partes)


def por_mes(linhas: list[dict]) -> list[dict]:
    meses = defaultdict(list)
    for linha in linhas:
        if len(linha["data"]) >= 7:
            meses[linha["data"][:7]].append(linha["preco"])
    tabela = []
    for mes in sorted(meses):
        precos = sorted(meses[mes])
        tabela.append({"mes": mes, "n": len(precos), "q1": estatistica.quantil(precos, 0.25),
                       "mediana": estatistica.quantil(precos, 0.5), "q3": estatistica.quantil(precos, 0.75)})
    return tabela


def evolucao(meses: list[dict]) -> str:
    """Mediana mensal com a faixa entre os quartis. Meses com poucos preços ficam de fora."""
    pontos = [mes for mes in meses if mes["n"] >= MINIMO_POR_MES]
    if len(pontos) < 3:
        return '<p class="nota">Não há meses suficientes com pelo menos cinco preços para desenhar a evolução.</p>'
    largura, altura, esquerda, base, topo = 720, 260, 64, 210, 20
    area = largura - esquerda - 16
    minimo = min(mes["q1"] for mes in pontos) * 0.95
    maximo = min(max(mes["q3"] for mes in pontos) * 1.05, sys.float_info.max)

    def indice_do_mes(mes: str) -> int:
        return int(mes[:4]) * 12 + int(mes[5:7])

    primeiro, ultimo = indice_do_mes(pontos[0]["mes"]), indice_do_mes(pontos[-1]["mes"])

    def x(mes: str) -> float:
        return esquerda + (indice_do_mes(mes) - primeiro) / max(ultimo - primeiro, 1) * area

    def y(valor: float) -> float:
        return base - ((valor - minimo) / (maximo - minimo) if maximo > minimo else 0.5) * (base - topo)

    faixa = " ".join(f"{x(mes['mes']):.1f},{y(mes['q3']):.1f}" for mes in pontos) + " " + \
            " ".join(f"{x(mes['mes']):.1f},{y(mes['q1']):.1f}" for mes in reversed(pontos))
    linha = " ".join(f"{x(mes['mes']):.1f},{y(mes['mediana']):.1f}" for mes in pontos)
    partes = [f'<svg viewBox="0 0 {largura} {altura}" role="img" aria-labelledby="t-evo d-evo" class="grafico">',
              '<title id="t-evo">Mediana mensal do preço unitário</title>',
              f'<desc id="d-evo">Linha da mediana de {pontos[0]["mes"]} a {pontos[-1]["mes"]}, com a faixa entre os '
              'quartis. Valores nominais, sem correção pela inflação. A tabela abaixo traz os mesmos números.</desc>']
    for valor in (minimo, minimo + (maximo - minimo) * 0.5, maximo):
        partes.append(f'<line class="grade" x1="{esquerda}" x2="{largura - 16}" y1="{y(valor):.1f}" y2="{y(valor):.1f}"/>'
                      f'<text class="eixo" x="{esquerda - 6}" y="{y(valor) + 4:.1f}" text-anchor="end">{e(potencia_no_eixo(valor) or reais(valor))}</text>')
    partes.append(f'<polygon class="faixa" points="{faixa}"/><polyline class="linha" points="{linha}"/>')
    for mes in pontos:
        partes.append(f'<circle class="ponto" cx="{x(mes["mes"]):.1f}" cy="{y(mes["mediana"]):.1f}" r="4">'
                      f'<title>{mes["mes"]}: mediana {e(reais(mes["mediana"]))}, quartis {e(reais(mes["q1"]))} a '
                      f'{e(reais(mes["q3"]))}, {mes["n"]} preços</title></circle>')
    for mes, ancora in ((pontos[0], "start"), (pontos[len(pontos) // 2], "middle"), (pontos[-1], "end")):
        partes.append(f'<text class="eixo" x="{x(mes["mes"]):.1f}" y="{base + 18}" text-anchor="{ancora}">{mes["mes"]}</text>')
    partes.append(f'<text class="rotulo" x="{x(pontos[-1]["mes"]) - 6:.1f}" y="{y(pontos[-1]["mediana"]) - 10:.1f}" '
                  f'text-anchor="end">{e(reais(pontos[-1]["mediana"]))}</text></svg>')
    return "".join(partes)


# ---------- página ----------

def tabela(cabecalho: list[str], linhas: list[list[str]], legenda: str, numericas: tuple[int, ...] = ()) -> str:
    """Tabela HTML. As células chegam aqui já escapadas."""
    topo = "".join(f'<th scope="col"{" class=num" if indice in numericas else ""}>{e(nome)}</th>'
                   for indice, nome in enumerate(cabecalho))
    corpo = "".join("<tr>" + "".join(f'<td{" class=num" if indice in numericas else ""}>{celula}</td>'
                                     for indice, celula in enumerate(linha)) + "</tr>" for linha in linhas)
    return (f'<div class="rolagem"><table><caption>{e(legenda)}</caption><thead><tr>{topo}</tr></thead>'
            f'<tbody>{corpo}</tbody></table></div>')


def pagina(codigo: int, descricao: str, linhas: list[dict], coletado_em: str) -> str:
    validas = comparaveis(linhas)
    if not validas:
        raise ValueError("Nenhum preço comparável: nenhuma compra do código tem critério confirmado como preço unitário")
    unidades = Counter(linha["unidade"] for linha in validas)
    principal = unidades.most_common(1)[0][0]
    # A lista de compras traz todas as da unidade; números, gráficos e tabelas usam só as comparáveis.
    da_unidade = [linha for linha in linhas if linha["unidade"] == principal]
    validas_da_unidade = comparaveis(da_unidade)
    precos = [linha["preco"] for linha in validas_da_unidade]
    resumo = estatistica.resumo(precos)
    limites = estatistica.limites_de_valor_atipico(precos)
    atipicos = sum(1 for linha in validas_da_unidade if linha["atipico"])
    datas = sorted(linha["data"] for linha in linhas if linha["data"])
    meses = por_mes(validas_da_unidade)
    por_criterio = Counter(linha["criterio"] for linha in linhas)
    notas_de_criterio = []
    if por_criterio[MAIOR_DESCONTO]:
        notas_de_criterio.append(
            f'<p class="nota">Compras julgadas por maior desconto: {inteiro(por_criterio[MAIOR_DESCONTO])}. '
            'Nesse critério o campo de preço unitário pode trazer um valor que não é unitário.</p>')
    if por_criterio[NAO_CONFIRMADO]:
        notas_de_criterio.append(
            f'<p class="nota">Compras com critério de julgamento não confirmado: {inteiro(por_criterio[NAO_CONFIRMADO])}. '
            'A fonte não diz se o preço delas é unitário.</p>')
    if notas_de_criterio:
        notas_de_criterio.append('<p class="nota">Essas compras aparecem na lista de compras e no CSV, com selo, mas ficam '
                                 'fora da mediana, dos quartis, dos gráficos e da regra de valor atípico.</p>')
    nota_de_criterio = "\n".join(notas_de_criterio)

    linhas_unidades = []
    for unidade, quantidade in unidades.most_common():
        grupo = [linha for linha in validas if linha["unidade"] == unidade]
        r = estatistica.resumo([linha["preco"] for linha in grupo])
        fora = sum(1 for linha in grupo if linha["atipico"])
        avaliado = estatistica.limites_de_valor_atipico([linha["preco"] for linha in grupo]) is not None
        linhas_unidades.append([e(unidade), inteiro(quantidade), e(reais(r["q1"])), e(reais(r["mediana"])),
                                e(reais(r["q3"])), inteiro(fora) if avaliado else "poucos preços"])
    ufs = defaultdict(list)
    for linha in validas_da_unidade:
        ufs[linha["uf"] or "sem UF"].append(linha["preco"])
    linhas_ufs = [[e(uf), inteiro(len(valores)), e(reais(estatistica.quantil(sorted(valores), 0.5)))]
                  for uf, valores in sorted(ufs.items(), key=lambda par: -len(par[1]))]
    linhas_meses = [[mes["mes"], inteiro(mes["n"]), e(reais(mes["q1"])), e(reais(mes["mediana"])), e(reais(mes["q3"]))]
                    for mes in reversed(meses)]
    fornecedores = privacidade.agregar_fornecedores([linha["fornecedor"] for linha in linhas])
    linhas_fornecedores = [[e(fornecedor["nome"]), inteiro(fornecedor["registros"])] for fornecedor in fornecedores[:15]
                           if fornecedor["classe"] == privacidade.PESSOA_JURIDICA]
    linhas_fornecedores += [[e(fornecedor["nome"]), inteiro(fornecedor["registros"])] for fornecedor in fornecedores
                            if fornecedor["classe"] != privacidade.PESSOA_JURIDICA]
    linhas_compras = []
    for linha in da_unidade[:LINHAS_NA_TABELA]:
        marcas = []
        if linha["atipico"]:
            marcas.append('<span class="selo">valor atípico</span>')
        if linha["criterio"] != PRECO_UNITARIO:
            marcas.append(f'<span class="selo neutro">{e(linha["criterio"])}</span>')
        origem = f'<a href="{e(linha["link"])}" rel="noopener noreferrer">ver a compra</a>' if linha["link"] else "sem link"
        linhas_compras.append([e(linha["data"]), e(reais(linha["preco"])) + " " + " ".join(marcas),
                               e(f'{linha["quantidade"]:g}' if isinstance(linha["quantidade"], (int, float)) else ""),
                               e(linha["orgao"]), e(linha["uf"]), e(linha["esfera"]), e(linha["marca"]),
                               e(nome_do_fornecedor(linha["fornecedor"])), origem])

    faixa = e(texto_da_faixa(limites))
    return f'''<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<title>Preços pagos: código {codigo}</title>
<link rel="stylesheet" href="prova.css">
</head>
<body>
<header>
<p class="aviso">Prova de conceito local. Não é o site e não está publicada.</p>
<p class="trilha">Material · código de catálogo {codigo}</p>
<h1>{e(descricao)}</h1>
<p class="fonte">Fonte: {e(FONTE)}. Compras de {e(datas[0])} a {e(datas[-1])}. Coleta em {e(coletado_em[:10])}.</p>
<button type="button" id="tema" aria-pressed="false">Alternar tema claro e escuro</button>
</header>
<main>
<section aria-labelledby="h-resumo">
<h2 id="h-resumo">Quanto se pagou por {e(principal)}</h2>
<p class="nota">{e(principal)} é a unidade de fornecimento com mais registros ({inteiro(len(validas_da_unidade))} de {inteiro(len(validas))}).
Preços de unidades diferentes não são misturados.</p>
{nota_de_criterio}
<dl class="numeros">
<div><dt>Mediana</dt><dd>{e(reais(resumo["mediana"]))}</dd></div>
<div><dt>Metade dos preços fica entre</dt><dd>{e(reais(resumo["q1"]))} e {e(reais(resumo["q3"]))}</dd></div>
<div><dt>Registros de preço</dt><dd>{inteiro(resumo["n"])}</dd></div>
<div><dt>Valores atípicos</dt><dd>{inteiro(atipicos)}</dd></div>
</dl>
<h3>Distribuição</h3>
<p class="legenda"><span class="chave barra"></span> dentro da faixa <span class="chave barra atipica"></span> valores atípicos</p>
{histograma(validas_da_unidade, limites)}
<h3>Evolução no tempo</h3>
<p class="nota">Mediana de cada mês com pelo menos {MINIMO_POR_MES} preços; a faixa clara vai do primeiro ao terceiro quartil.
Valores nominais, sem correção pela inflação.</p>
{evolucao(meses)}
{tabela(["Mês", "Preços", "1º quartil", "Mediana", "3º quartil"], linhas_meses, "Preço por mês, " + principal, (1, 2, 3, 4))}
</section>
<section aria-labelledby="h-atipico">
<h2 id="h-atipico">O que é valor atípico aqui</h2>
<p>É uma marcação estatística, não uma conclusão sobre a compra. {faixa}, o preço fica longe do que
a maioria pagou pela mesma unidade. A regra compara o logaritmo de cada preço com os quartis do grupo:
fica marcado o que passa de 1,5 vez a distância entre os quartis. Grupos com menos de
{estatistica.MINIMO_PARA_REGRA} preços não recebem marcação.</p>
<p>Causas possíveis: erro de digitação, unidade diferente da informada, especificação diferente dentro do
mesmo código, quantidade comprada, região, data, ou preço registrado como total em vez de unitário.
Compras julgadas por maior desconto ou com critério de julgamento não confirmado não passam pela regra.</p>
</section>
<section aria-labelledby="h-unidades">
<h2 id="h-unidades">Todas as unidades deste código</h2>
{tabela(["Unidade de fornecimento", "Preços", "1º quartil", "Mediana", "3º quartil", "Valores atípicos"], linhas_unidades,
        "Preço por unidade de fornecimento", (1, 2, 3, 4, 5))}
</section>
<section aria-labelledby="h-uf">
<h2 id="h-uf">Por estado, {e(principal)}</h2>
{tabela(["UF", "Preços", "Mediana"], linhas_ufs, "Mediana por estado", (1, 2))}
</section>
<section aria-labelledby="h-forn">
<h2 id="h-forn">Quem forneceu</h2>
<p class="nota">Pessoas físicas e empresários individuais não são identificados. Quando a fonte não confirma que o
fornecedor é uma sociedade, o nome também não aparece.</p>
{tabela(["Fornecedor", "Registros"], linhas_fornecedores, "Fornecedores com mais registros, todas as unidades", (1,))}
</section>
<section aria-labelledby="h-compras">
<h2 id="h-compras">Compras mais recentes, {e(principal)}</h2>
<p class="nota">As {inteiro(min(LINHAS_NA_TABELA, len(da_unidade)))} mais recentes. O arquivo
<a href="{codigo}.csv" download>CSV</a> traz todos os {inteiro(len(linhas))} registros, de todas as unidades.</p>
{tabela(["Data", "Preço unitário", "Quantidade", "Órgão", "UF", "Esfera", "Marca", "Fornecedor", "Origem"], linhas_compras,
        "Compras mais recentes", (1, 2))}
</section>
</main>
<footer><p>Encontrou um erro? O site terá um canal para reportar. Nesta prova, anote o código e a data da compra.</p></footer>
<script src="prova.js"></script>
</body>
</html>
'''


CSS = '''
:root { color-scheme: light; --fundo:#fcfcfb; --painel:#f3f2ee; --texto:#0b0b0b; --texto2:#52514e; --borda:#d9d7cf;
  --serie1:#2a78d6; --serie2:#eb6834; --faixa:#2a78d633; }
@media (prefers-color-scheme: dark) { :root:where(:not([data-theme="light"])) { color-scheme: dark; --fundo:#1a1a19;
  --painel:#242422; --texto:#f0efec; --texto2:#c3c2b7; --borda:#3b3a36; --serie1:#3987e5; --serie2:#d95926; --faixa:#3987e540; } }
:root[data-theme="dark"] { color-scheme: dark; --fundo:#1a1a19; --painel:#242422; --texto:#f0efec; --texto2:#c3c2b7;
  --borda:#3b3a36; --serie1:#3987e5; --serie2:#d95926; --faixa:#3987e540; }
* { box-sizing: border-box; }
body { margin:0; background:var(--fundo); color:var(--texto); font:16px/1.5 Georgia, "Times New Roman", serif; }
header, main, footer { max-width: 60rem; margin: 0 auto; padding: 1rem; }
h1 { font-size: 1.5rem; line-height: 1.25; margin: .25rem 0 .5rem; overflow-wrap: anywhere; }
h2 { font-size: 1.2rem; margin: 2.25rem 0 .5rem; border-top: 2px solid var(--texto); padding-top: .6rem; }
h3 { font-size: 1rem; margin: 1.5rem 0 .25rem; }
.trilha, .fonte, .nota, .legenda, caption, footer, th { font-family: system-ui, "Segoe UI", sans-serif; }
.trilha { text-transform: uppercase; letter-spacing: .06em; font-size: .75rem; color: var(--texto2); margin: 0; }
.fonte, .nota, .legenda, footer { color: var(--texto2); font-size: .875rem; }
.aviso { font: .8rem system-ui, sans-serif; background: var(--painel); border-left: 4px solid var(--texto); padding: .4rem .6rem; }
button { font: .8rem system-ui, sans-serif; background: none; color: var(--texto); border: 1px solid var(--borda);
  border-radius: 4px; padding: .5rem .7rem; min-height: 44px; cursor: pointer; }
button:focus-visible, a:focus-visible { outline: 3px solid var(--serie1); outline-offset: 2px; }
a { color: inherit; text-underline-offset: 2px; }
.numeros { display: grid; grid-template-columns: repeat(auto-fit, minmax(11rem, 1fr)); gap: 1rem; margin: 1rem 0; }
.numeros div { border-top: 1px solid var(--borda); padding-top: .4rem; }
.numeros dt { font: .8rem system-ui, sans-serif; color: var(--texto2); }
.numeros dd { margin: 0; font-size: 1.35rem; font-variant-numeric: tabular-nums; }
.grafico { width: 100%; height: auto; display: block; }
.grafico text { font: 11px system-ui, sans-serif; fill: var(--texto2); }
.grafico .rotulo { fill: var(--texto); font-size: 12px; }
.grade { stroke: var(--borda); stroke-width: 1; }
.base { stroke: var(--texto2); stroke-width: 1; }
.barra { fill: var(--serie1); }
.barra.atipica { fill: var(--serie2); }
.marca { stroke: var(--texto2); stroke-width: 1; stroke-dasharray: 3 3; }
.marca.forte { stroke: var(--texto); stroke-width: 2; stroke-dasharray: none; }
.faixa { fill: var(--faixa); }
.linha { fill: none; stroke: var(--serie1); stroke-width: 2; stroke-linejoin: round; }
.ponto { fill: var(--serie1); stroke: var(--fundo); stroke-width: 2; }
.chave { display: inline-block; width: .8rem; height: .8rem; border-radius: 2px; background: var(--serie1); margin: 0 .25rem 0 .6rem; vertical-align: -1px; }
.chave.atipica { background: var(--serie2); }
.rolagem { overflow-x: auto; margin: .75rem 0; }
table { border-collapse: collapse; width: 100%; font-size: .875rem; font-variant-numeric: tabular-nums; }
caption { text-align: left; color: var(--texto2); font-size: .8rem; padding-bottom: .3rem; }
th, td { text-align: left; padding: .4rem .6rem .4rem 0; border-bottom: 1px solid var(--borda); vertical-align: top; }
th { font-size: .75rem; color: var(--texto2); font-weight: 600; }
.num { text-align: right; white-space: nowrap; }
.selo { font: .7rem system-ui, sans-serif; border: 1px solid var(--serie2); border-radius: 3px; padding: 0 .3rem; white-space: nowrap; }
.selo.neutro { border-color: var(--borda); }
'''

JS = '''// Alterna entre tema claro e escuro e lembra a escolha neste navegador.
(function () {
  var raiz = document.documentElement, botao = document.getElementById("tema");
  var guardado = null;
  try { guardado = localStorage.getItem("tema"); } catch (erro) { guardado = null; }
  if (guardado === "dark" || guardado === "light") { raiz.setAttribute("data-theme", guardado); }
  botao.addEventListener("click", function () {
    var escuro = raiz.getAttribute("data-theme") === "dark" ||
      (!raiz.getAttribute("data-theme") && window.matchMedia("(prefers-color-scheme: dark)").matches);
    var novo = escuro ? "light" : "dark";
    raiz.setAttribute("data-theme", novo);
    botao.setAttribute("aria-pressed", String(novo === "dark"));
    try { localStorage.setItem("tema", novo); } catch (erro) { /* sem armazenamento, só não lembra */ }
  });
}());
'''


def exportar_csv(linhas: list[dict]) -> str:
    cabecalho = ["data", "preco_unitario", "quantidade", "unidade", "valor_atipico", "criterio_de_julgamento", "orgao", "uf",
                 "municipio", "esfera", "marca", "fornecedor", "documento_fornecedor", "descricao", "origem"]
    marcacao = {True: "sim", False: "não", None: "não avaliado"}
    corpo = [[linha["data"], linha["preco"], linha["quantidade"], linha["unidade"], marcacao[linha["atipico"]],
              linha["criterio"], linha["orgao"], linha["uf"], linha["municipio"], linha["esfera"],
              linha["marca"], nome_do_fornecedor(linha["fornecedor"]), linha["fornecedor"]["documento"] or "",
              linha["descricao"], linha["link"] or ""] for linha in linhas]
    return gerar_csv(cabecalho, corpo)


def main() -> None:
    m = Medicao()
    SAIDA.mkdir(parents=True, exist_ok=True)
    (SAIDA / "prova.css").write_text(CSS, encoding="utf-8")
    (SAIDA / "prova.js").write_text(JS, encoding="utf-8")
    resumo = []
    for codigo in CODIGOS_DA_PROVA:
        registros = baixar_precos(m, codigo)
        linhas = preparar(registros)
        descricao = (registros[0].get("descricaoItem") or "").strip()
        html = pagina(codigo, descricao, linhas, m.ultima)
        (SAIDA / f"{codigo}.html").write_text(html, encoding="utf-8")
        (SAIDA / f"{codigo}.csv").write_text(exportar_csv(linhas), encoding="utf-8-sig", newline="")
        classes = Counter(linha["fornecedor"]["classe"] for linha in linhas)
        resumo.append({"codigo": codigo, "registros_na_fonte": len(registros), "linhas_na_pagina": len(linhas),
                       "unidades": len({linha["unidade"] for linha in linhas}),
                       "valores_atipicos": sum(1 for linha in linhas if linha["atipico"]),
                       "linhas_por_criterio": {classe: sum(1 for linha in linhas if linha["criterio"] == classe)
                                               for classe in (PRECO_UNITARIO, MAIOR_DESCONTO, NAO_CONFIRMADO)},
                       "linhas_com_link": sum(1 for linha in linhas if linha["link"]),
                       "fornecedor_por_classe": dict(classes.most_common()),
                       "linhas_com_fornecedor_mascarado": sum(quantidade for classe, quantidade in classes.items()
                                                              if classe != privacidade.PESSOA_JURIDICA),
                       "bytes_html": len(html.encode("utf-8")),
                       "bytes_csv": (SAIDA / f"{codigo}.csv").stat().st_size})
    gravar("m09_prova_de_conceito", __doc__.splitlines()[0], m, {
        "tipo": "contagem sobre todos os registros dos dois códigos",
        "saida": "build/prova/ (fora do Git)", "paginas": resumo})


if __name__ == "__main__":
    main()
