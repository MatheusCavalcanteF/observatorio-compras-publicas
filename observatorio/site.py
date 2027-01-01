"""Páginas estáticas da primeira versão, montadas só a partir dos arquivos de `dados/`.

Este módulo não lê registro da fonte nem conhece fornecedor mascarado: o que não está nos JSON já
mascarados não tem como chegar à página. Todo texto passa por `escapar_html`, todo link de compra é
conferido de novo contra o domínio oficial, e as páginas saem com uma política de conteúdo que só
aceita estilo, script e imagem do próprio site.

Páginas: `index.html` (busca e cobertura), `materiais.html` (lista inteira, funciona sem script),
`material/<pdm>.html` (e uma por código e unidade, se forem mais de DETALHES_NA_PAGINA), `orgaos.html` (unidades compradoras com página), `orgao/<uasg>.html` (o que cada uma comprou, ao lado
de órgãos parecidos), `fornecedores.html` (pessoas jurídicas que aparecem com nome, e quantas não aparecem, fora dos buscadores),
`fornecedor/<cnpj>.html` (o que cada uma forneceu e para quem, fora dos buscadores), `qualidade.html` (o que a fonte preenche), `dados.html`
(arquivos para baixar e novidades) e `metodologia.html`
(regras e canal de erro). O `feed.xml`, em Atom, avisa o que mudou em cada publicação. Com o endereço público do site saem também o
`sitemap.xml`, com as páginas que os buscadores podem ler, e a `404.html`, que o GitHub Pages devolve num endereço que não existe.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

from investigacao import privacidade as p
from investigacao.estatistica import MINIMO_PARA_REGRA, distancia, limites_das_faixas, razao_finita
from investigacao.m09_prova_de_conceito import (DOMINIO_DA_COMPRA, ESFERAS, MINIMO_POR_MES, _mantissa_e_potencia,
                                                inteiro, potencia_no_eixo, rotulos_distintos)
from investigacao.texto import escapar_html as e
from investigacao.texto import sem_acentos, url_segura
from observatorio import novidades, orgaos, precos
from observatorio import perfil_fornecedor as perfil
from observatorio import ipca as inflacao
from observatorio import referencias as varejo
from observatorio.exportar import COMPRAS_RECENTES, LINHAS_NO_CSV, MINIMO_PARA_QUARTIS, decimal_brasileiro
from observatorio.qualidade import MINIMO_DE_REGISTROS, O_QUE_MEDE

NOME = "Observatório de Compras Públicas"
TITULO_DO_FEED = f"{NOME} — Novos dados"
ESTATICOS = Path(__file__).with_name("estaticos")
CARTAO = "cartao.png"  # a imagem de quem compartilha um link do site, com 1200 por 630 pontos
FORA_DOS_BUSCADORES = '<meta name="robots" content="noindex">'
MAIORES_NA_INICIAL = 12
MESES_NO_GRAFICO = 3
PONTOS_VISIVEIS = 24  # com mais meses que isto, os pontos se encostam e só o último aparece
COMPRADORAS_NA_PAGINA = 100  # as com mais registros; o JSON traz todas as que têm o mínimo
COMPARACOES_NA_PAGINA = 200  # as com mais registros; o JSON do órgão traz todas
ITENS_NA_PAGINA = 200  # códigos e unidades de um fornecedor, os com mais registros; o JSON dele traz todos
COMPRADORES_NA_PAGINA = 200  # unidades que compraram de um fornecedor, as com mais registros; o JSON dele traz todas
DETALHES_NA_PAGINA = 20  # combinações de código e unidade de um material, as com mais registros; acima disso, cada uma tem a própria página
UNIDADE_NO_ENDERECO = 120  # caracteres; com o material, o código e o desempate, o nome do arquivo fica longe do limite de 255 bytes
REFERENCIAS_NA_PAGINA = 30  # as dos meses mais recentes; o JSON do material traz todas
CLASSES_NA_NOVIDADE = 6  # na tabela da página; o feed e o JSON trazem todas
MAXIMO_RESPONSAVEL = 200  # caracteres da identificação opcional de quem mantém o site
PRODUTOS_DA_ANP = {"GASOLINA": "gasolina comum", "DIESEL": "diesel S500", "DIESEL S10": "diesel S10", "GLP": "gás de cozinha"}

_PDM = re.compile(r"[0-9]{1,10}")
_VERIFICACAO = re.compile(r"[A-Za-z0-9_-]{20,100}")

COBERTURA = ("Só entram materiais comprados pelo Compras.gov.br, o sistema de compras do governo federal, que também "
             "atende parte dos estados e municípios. Compras feitas em outros sistemas, que são a maior parte das "
             "municipais, e contratações de serviço não estão aqui.")
CAUSAS = (
    "a unidade do registro não é a que foi comprada, como a caixa lançada como a embalagem menor ou o lote inteiro "
    "lançado com quantidade 1",
    "o que foi comprado é outro produto ou serviço, dentro do mesmo código de catálogo",
    "o preço é real e está longe da mediana por causa da marca, da região, da data ou da disputa",
)


# ---------- formatos ----------

def _potencia_de_dez(valor: float, casas: int = 2) -> str:
    """Notação científica em português, pulando 11 casas decimais para nunca formar 11 algarismos seguidos."""
    if casas >= 11:
        casas += 1
    return " × ".join(_mantissa_e_potencia(valor, casas))


def preco(valor: float | None, casas_a_mais: int = 0) -> str:
    """Reais com duas casas; abaixo de R$ 1, até seis, sem zeros sobrando; os extremos, em potência de dez."""
    if valor is None:
        return "sem preço"
    modulo = abs(valor)
    if modulo == 0:
        return "R$ 0,00"
    if modulo >= 1e15 or not round(valor, 6):
        return f"R$ {_potencia_de_dez(valor, 2 + casas_a_mais)}"
    casas_base = 2 if modulo >= 1 else 4 if modulo >= 0.0001 else 6
    casas = casas_base + casas_a_mais
    if casas >= 10:
        return f"R$ {_potencia_de_dez(valor, 2 + casas_a_mais)}"
    texto = f"{valor:,.{casas}f}".replace(",", "_").replace(".", ",").replace("_", ".")
    if modulo < 1:
        inteira, decimais = texto.rsplit(",", 1)
        texto = f"{inteira},{decimais.rstrip('0').ljust(2, '0')}"
    return f"R$ {texto}"


def preco_no_eixo(valor: float) -> str:
    normal = f"R$ {inteiro(valor)}" if valor >= 1 and (valor >= 1000 or float(valor).is_integer()) else preco(valor)
    return potencia_no_eixo(valor) or normal


def numero(valor: float | None) -> str:
    if valor is None:
        return ""
    if valor == 0:
        return "0"
    arredondado = round(valor, 6)
    if not arredondado:
        return _potencia_de_dez(valor)
    sinal = "-" if arredondado < 0 else ""
    inteira, _, decimais = decimal_brasileiro(abs(arredondado)).partition(",")
    return sinal + inteiro(inteira) + (f",{decimais}" if decimais else "")


def data(valor: str | None) -> str:
    return f"{valor[8:10]}/{valor[5:7]}/{valor[:4]}" if valor else "sem data"


def mes_e_ano(valor: str) -> str:
    return f"{valor[5:7]}/{valor[:4]}"


def parcela(valor: float) -> str:
    return "menos de 0,1%" if 0 < valor < 0.001 else f"{valor * 100:.1f}%".replace(".", ",")


def de_um_total(parte: int, total: int) -> str:
    """Percentual que só diz 100% se for tudo, e a contagem no lugar dele quando os registros são poucos."""
    if not total:
        return "não se aplica"
    if total < MINIMO_DE_REGISTROS:
        return f"{inteiro(parte)} de {inteiro(total)}"
    return "mais de 99,9%" if 0.9995 <= parte / total < 1 else parcela(parte / total)


def sem_correcao(quantos: dict[str, int]) -> str:
    """Quantos preços ficaram só com o valor da época, e por quê. Vazio se todos foram corrigidos."""
    motivos = ((inflacao.DEPOIS, "de mês posterior ao último IPCA divulgado"), (inflacao.SEM_DATA, "sem data da compra"),
               (inflacao.ANTES, "de antes do começo da série"))
    partes = [f"{inteiro(quantos[motivo])} {texto}" for motivo, texto in motivos if quantos[motivo]]
    return " e ".join([", ".join(partes[:-1]), partes[-1]] if len(partes) > 1 else partes)


def cnpj(valor: str) -> str:
    return perfil.cnpj_formatado(valor) if len(valor) == 14 else valor


def tamanho(valor: int) -> str:
    return f"{valor / 1e6:.1f} MB".replace(".", ",") if valor >= 1e6 else f"{max(valor / 1e3, 0.1):.1f} kB".replace(".", ",")


def plural(quantos: int, singular: str, varios: str) -> str:
    return f"{inteiro(quantos)} {singular if quantos == 1 else varios}"


def nome_do_material(pdm: str, nome: str | None) -> str:
    return nome or f"Material {pdm}"


def nome_da_unidade_compradora(uasg: str, nome: str | None) -> str:
    return nome or f"UASG {uasg}"


def classe_com_nome(classe: int, nome: str | None) -> str:
    """O código e o nome da classe, ou só o código. O nome sai escapado."""
    return f"{int(classe)}, {e(nome)}" if nome else str(int(classe))


def ancora(codigo: int, unidade: str) -> str:
    """Endereço do grupo dentro da página, pelo código e pela unidade, para o link valer depois de nova carga. A unidade que passa de
    UNIDADE_NO_ENDERECO é cortada e termina com um resumo dela, porque o endereço também é nome de arquivo."""
    trecho = re.sub(r"[^a-z0-9]+", "-", sem_acentos(unidade).lower()).strip("-") or "sem-unidade"
    if len(trecho) > UNIDADE_NO_ENDERECO:
        resumo = hashlib.sha256(unidade.encode("utf-8")).hexdigest()[:12]
        trecho = f"{trecho[:UNIDADE_NO_ENDERECO - len(resumo) - 1].rstrip('-')}-{resumo}"
    return f"codigo-{int(codigo)}-{trecho}"


# ---------- peças da página ----------

def pagina(titulo: str, corpo: str, raiz: str = "", atual: str = "", scripts: tuple[str, ...] = (),
           conexao: bool = False, procedencia: str = "", nos_buscadores: bool = True, descricao: str = "") -> str:
    """Moldura comum. `titulo` e `descricao` são texto; `corpo` e `procedencia` já chegam escapados. A descrição é o que o buscador e a
    prévia de um link mostram abaixo do título."""
    politica = ("default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
                + ("connect-src 'self'; " if conexao else "") + "base-uri 'none'; form-action 'none'")
    menu = "".join(f'<a href="{raiz}{destino}"{" aria-current=" + chr(34) + "page" + chr(34) if destino == atual else ""}>{nome}</a>'
                   for destino, nome in (("materiais.html", "Materiais"), ("orgaos.html", "Órgãos"),
                                         ("fornecedores.html", "Fornecedores"),
                                         ("qualidade.html", "Qualidade dos dados"),
                                         ("dados.html", "Baixar dados"),
                                         ("metodologia.html", "Metodologia")))
    fim = "".join(f'<script src="{raiz}{script}" defer></script>\n' for script in scripts)
    resumo = (f'\n<meta name="description" property="og:description" content="{e(descricao)}">\n'
              f'<meta property="og:title" content="{e(titulo)}">' if descricao else "")
    return f'''<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{politica}">
<meta name="referrer" content="no-referrer">{"" if nos_buscadores else chr(10) + FORA_DOS_BUSCADORES}
<title>{e(titulo)}</title>{resumo}
<link rel="icon" href="{raiz}icone.svg" type="image/svg+xml">
<link rel="stylesheet" href="{raiz}estilo.css">
<link rel="alternate" type="application/atom+xml" title="{TITULO_DO_FEED}" href="{raiz}feed.xml">
<script src="{raiz}tema.js"></script>
{fim}</head>
<body>
<a class="pular" href="#conteudo">Pular para o conteúdo</a>
<header class="topo">
<a class="nome" href="{raiz}index.html">{NOME}</a>
<nav aria-label="Páginas">{menu}</nav>
<button type="button" id="tema" hidden>Mudar tema</button>
</header>
<main id="conteudo">
{corpo}
</main>
<footer class="rodape">
<p>{procedencia}</p>
<p><a href="{raiz}feed.xml">Avisos de novos dados</a>: qualquer leitor de RSS ou Atom acompanha as cargas novas, sem cadastro.</p>
<p>Achou um erro ou quer pedir a retirada de um dado? <a href="{raiz}metodologia.html#reportar">Veja como avisar</a>.</p>
</footer>
</body>
</html>
'''


def tabela(cabecalho: list[str], linhas: list[list[str]], legenda: str, numericas: tuple[int, ...] = (),
           classe: str = "", texto: tuple[int, ...] = ()) -> str:
    """Tabela que rola sozinha na tela estreita. A primeira célula é o título da linha. As células chegam escapadas."""
    def marca(indice: int) -> str:
        nomes = ["num"] * (indice in numericas) + ["texto"] * (indice in texto)
        return f' class="{" ".join(nomes)}"' if nomes else ""

    # Sem </th>, </td> e </tr>: no HTML5 esses fechamentos são opcionais (§13.1.2.4) e o DOM é o mesmo.
    # São muitos bytes a menos nas milhares de páginas.
    topo = "".join(f'<th scope="col"{marca(i)}>{e(nome)}' for i, nome in enumerate(cabecalho))
    corpo = "".join("<tr>" + "".join(f'<th scope="row"{marca(i)}>{celula}' if i == 0 else f"<td{marca(i)}>{celula}"
                                     for i, celula in enumerate(linha)) for linha in linhas)
    return (f'<div class="rolagem" role="region" tabindex="0" aria-label="{e(legenda)}">'
            f'<table{f" class={chr(34)}{classe}{chr(34)}" if classe else ""}><caption>{e(legenda)}</caption>'
            f"<thead><tr>{topo}</thead><tbody>{corpo}</tbody></table></div>")


def equivalente(conteudo: str) -> str:
    return f'<details class="equivalente"><summary>Ver os números em tabela</summary>{conteudo}</details>'


def origem(link: str | None) -> str | None:
    """O link gravado no JSON, conferido de novo: domínio oficial e nada além dele."""
    return url_segura(link, (DOMINIO_DA_COMPRA,)) if link else None


# ---------- gráficos ----------

LARGURA, ALTURA, TOPO, BASE, DIREITA = 400, 236, 30, 196, 388


def _barra(x: float, y: float, largura: float, altura: float, redonda: bool) -> str:
    """Contorno de uma barra: pé reto na base e, na ponta do dado, cantos arredondados."""
    raio = min(4.0, altura, largura / 2) if redonda else 0.0
    if not raio:
        return f"M{x:.1f} {y + altura:.1f}V{y:.1f}h{largura:.1f}v{altura:.1f}z"
    return (f"M{x:.1f} {y + altura:.1f}V{y + raio:.1f}q0 {-raio:.1f} {raio:.1f} {-raio:.1f}h{largura - 2 * raio:.1f}"
            f"q{raio:.1f} 0 {raio:.1f} {raio:.1f}V{y + altura:.1f}z")


def _nome_da_faixa(distribuicao: dict, limites: list[str], indice: int) -> str:
    if indice == 0 and distribuicao["abaixo"]:
        return f"até {limites[1]}"
    if indice == len(limites) - 2 and distribuicao["acima"]:
        return f"{limites[-2]} ou mais"
    return f"{limites[indice]} a {limites[indice + 1]}"


def _largura_do_texto(texto: str, forte: bool = False) -> float:
    """Largura aproximada em 12 px para fontes sem serifa, com folga para Arial e Segoe UI."""
    base = sum(3.5 if letra in " .,\xa0" else 6.0 if letra in "⁻⁰¹²³⁴⁵⁶⁷⁸⁹" else 7.2 for letra in texto)
    return base * 1.05 if forte else base


def _margem_esquerda(rotulos: list[str], minimo: int) -> int:
    """Espaço à esquerda para nenhum rótulo do eixo Y cortar na borda do gráfico."""
    maior = max((_largura_do_texto(rotulo) for rotulo in rotulos), default=0.0)
    return max(minimo, math.ceil(maior + 7))


def _dentro_da_borda(x: float, texto: str) -> float:
    """O centro do rótulo: a marca, ou o ponto mais perto dela em que ele cabe no gráfico. A largura das letras é aproximada."""
    metade = sum(3.4 if letra in " .," else 6.8 for letra in texto) / 2 + 0.1
    return min(max(x, metade), LARGURA - metade)


def _sem_residuo(valor: float) -> float:
    """Tira do valor redondo o resíduo da conta em binário, sem zerar o que é menor que dez casas."""
    return round(valor, 10) if valor >= 1e-6 else float(f"{valor:.9e}")


def marcas_redondas(minimo: float, maximo: float, quantas: int = 3) -> list[float]:
    """Valores redondos para o eixo, todos dentro do intervalo. Entre os menores floats não há redondos: ficam os extremos."""
    bruto = (maximo - minimo) / quantas
    if bruto < sys.float_info.min:
        return [minimo, maximo]
    potencia = 10 ** math.floor(math.log10(bruto))
    passo = next(m * potencia for m in (1, 2, 2.5, 5, 10) if m * potencia >= bruto * (1 - 1e-9))
    primeiro = math.ceil(minimo / passo - 1e-9)
    ultimo = math.floor(maximo / passo + 1e-9)
    return [_sem_residuo(i * passo) for i in range(primeiro, ultimo + 1)]


def marcas_em_proporcao(baixo: float, alto: float, x, distancia: float = 62) -> list[float]:
    """Valores 1, 2 e 5 vezes potências de dez dentro do eixo, sem encostar um rótulo no outro.

    Num eixo estreito demais para ter dois deles, ficam os extremos.
    """
    ultima = min(math.ceil(math.log10(alto)), sys.float_info.max_10_exp)
    candidatos = [_sem_residuo(m * 10.0 ** potencia) for potencia in range(math.floor(math.log10(baixo)), ultima + 1) for m in (1, 2, 5)]
    marcas: list[float] = []
    for valor in candidatos:
        if baixo <= valor <= alto and x(valor) <= DIREITA - 16 and (not marcas or x(valor) - x(marcas[-1]) >= distancia):
            marcas.append(valor)
    return marcas if len(marcas) > 1 else [baixo, alto]


def grafico_da_distribuicao(grupo: dict, numero_do_grupo: int, referencia: str | None = None) -> str:
    distribuicao, resumo = grupo["distribuicao"], grupo["resumo"]
    faixas = distribuicao["faixas"]
    baixo, alto = distribuicao["eixo"]
    limites = rotulos_distintos(limites_das_faixas(baixo, alto, len(faixas)), preco)
    maior = max(sum(faixa) for faixa in faixas)
    marcas = [int(m) for m in marcas_redondas(0, maior) if m > 0 and float(m).is_integer()]
    esquerda = _margem_esquerda([inteiro(marca) for marca in marcas], 36)
    largura = (DIREITA - esquerda) / len(faixas)

    def x(valor: float) -> float:
        dentro = min(max(valor, baixo), alto)
        return esquerda + distancia(dentro, baixo) / distancia(alto, baixo) * (DIREITA - esquerda)

    def y(quantos: float) -> float:
        return BASE - quantos / maior * (BASE - TOPO)

    nome = f"g{numero_do_grupo}d"
    partes = [f'<svg class="grafico" viewBox="0 0 {LARGURA} {ALTURA}" role="img" aria-labelledby="{nome}t {nome}d">'
              f'<title id="{nome}t">Distribuição dos preços unitários</title>'
              f'<desc id="{nome}d">Histograma de {inteiro(resumo["precos"])} preços. Mediana {e(preco(resumo["mediana"]))}; metade '
              f'entre {e(preco(resumo["q1"]))} e {e(preco(resumo["q3"]))}. A tabela logo abaixo traz os mesmos números.</desc>'
              f'<rect class="quartis" x="{x(resumo["q1"]):.1f}" y="{TOPO}" '
              f'width="{max(x(resumo["q3"]) - x(resumo["q1"]), 1):.1f}" height="{BASE - TOPO}"/>']
    for marca in marcas:
        partes.append(f'<line class="grade" x1="{esquerda}" x2="{DIREITA}" y1="{y(marca):.1f}" y2="{y(marca):.1f}"/>'
                      f'<text x="{esquerda - 6}" y="{y(marca) + 4:.1f}" text-anchor="end">{inteiro(marca)}</text>')
    for indice, (comuns, atipicos) in enumerate(faixas):
        rotulo = _nome_da_faixa(distribuicao, limites, indice)
        inicio = esquerda + indice * largura + 1
        if comuns:
            partes.append(f'<path class="barra" d="{_barra(inicio, y(comuns), largura - 2, BASE - y(comuns), not atipicos)}">'
                          f'<title>{e(rotulo)}: {plural(comuns, "preço", "preços")}</title></path>')
        if atipicos:
            altura = max(BASE - y(atipicos) - (2 if comuns else 0), 1)
            partes.append(f'<path class="barra atipica" d="{_barra(inicio, y(comuns + atipicos), largura - 2, altura, True)}">'
                          f'<title>{e(rotulo)}: {plural(atipicos, "valor atípico", "valores atípicos")}</title></path>')
    meio = x(resumo["mediana"])
    ancoragem = "start" if meio < 100 else "end" if meio > 320 else "middle"
    partes.append(f'<line class="eixo" x1="{esquerda}" x2="{DIREITA}" y1="{BASE}" y2="{BASE}"/>'
                  f'<line class="mediana" x1="{meio:.1f}" x2="{meio:.1f}" y1="{TOPO - 8}" y2="{BASE}"/>'
                  f'<text class="forte" x="{meio:.1f}" y="{TOPO - 14}" text-anchor="{ancoragem}">'
                  f'mediana {e(preco(resumo["mediana"]))}</text>')
    for valor in marcas_em_proporcao(baixo, alto, x):
        rotulo = preco_no_eixo(valor)
        partes.append(f'<line class="eixo" x1="{x(valor):.1f}" x2="{x(valor):.1f}" y1="{BASE}" y2="{BASE + 4}"/>'
                      f'<text x="{_dentro_da_borda(x(valor), rotulo):.1f}" y="{BASE + 18}" text-anchor="middle">{e(rotulo)}</text>')
    partes.append(f'<text x="{esquerda}" y="{ALTURA - 4}">preço unitário, em escala de proporção</text></svg>')
    linhas = [[e(_nome_da_faixa(distribuicao, limites, i)), inteiro(faixa[0]), inteiro(faixa[1])]
              for i, faixa in enumerate(faixas) if sum(faixa)]
    legenda = ('<p class="legenda"><span>dentro da faixa da regra</span><span class="atipicos">valores atípicos</span></p>'
               if grupo["valores_atipicos"] else "")
    return (f'<figure><h4>Distribuição</h4>{legenda}{"".join(partes)}'
            f"<figcaption>A área clara vai do primeiro ao terceiro quartil.{' Valores da época.' if referencia else ''}</figcaption></figure>"
            + equivalente(tabela(["Preço unitário", "Dentro da faixa", "Valores atípicos"], linhas,
                                 "Preços por faixa; faixas sem preço ficam de fora", (1, 2))))


def _indice_do_mes(mes: str) -> int:
    return int(mes[:4]) * 12 + int(mes[5:7])


def _tabela_da_evolucao(meses: list[dict], corrigidos: dict[str, dict] | None) -> str:
    """Os números do gráfico, do mês mais recente para o mais antigo. `corrigidos` é o mesmo mês com os preços corrigidos."""
    def celulas(mes: dict | None) -> list[str]:
        if mes is None:
            return ["sem correção"] * 3
        return [e(preco(mes["q1"])) if mes["q1"] is not None else "poucos preços", e(preco(mes["mediana"])),
                e(preco(mes["q3"])) if mes["q3"] is not None else "poucos preços"]

    cabecalho = ["Mês", "Preços", "1º quartil", "Mediana", "3º quartil"]
    linhas = [[mes_e_ano(mes["mes"]), inteiro(mes["precos"]), *celulas(mes)] for mes in reversed(meses)]
    if corrigidos is not None:
        cabecalho += ["1º quartil corrigido", "Mediana corrigida", "3º quartil corrigido"]
        linhas = [linha + celulas(corrigidos.get(mes["mes"])) for linha, mes in zip(linhas, reversed(meses))]
    return tabela(cabecalho, linhas, "Preço por mês da compra", tuple(range(1, len(cabecalho))))


def grafico_da_evolucao(grupo: dict, numero_do_grupo: int, referencia: str | None = None) -> str:
    """Mediana mensal com a faixa entre os quartis, só dos meses com preços suficientes.

    Com `referencia`, a linha principal e a faixa são as dos preços corrigidos, e a mediana da época fica em cinza ao fundo.
    Sem meses corrigidos que bastem, o gráfico é o dos valores da época.
    """
    meses, corrigidos = grupo["por_mes"], grupo.get("corrigido", {}).get("por_mes") if referencia else None
    em_tabela = _tabela_da_evolucao(meses, {mes["mes"]: mes for mes in corrigidos} if corrigidos is not None else None)
    da_epoca = [mes for mes in meses if mes["q1"] is not None]
    if len(da_epoca) < MESES_NO_GRAFICO:
        return (f'<figure><h4>Evolução</h4><p class="nota">Menos de {MESES_NO_GRAFICO} meses têm {MINIMO_POR_MES} preços ou '
                f"mais, o mínimo para desenhar a linha.</p></figure>{equivalente(em_tabela)}")
    pontos = [mes for mes in corrigidos or [] if mes["q1"] is not None]
    corrigido = len(pontos) >= MESES_NO_GRAFICO
    if not corrigido:
        pontos = da_epoca
    menor, maior = min(mes["q1"] for mes in pontos), max(mes["q3"] for mes in pontos)
    if corrigido:
        menor, maior = min(menor, *(mes["mediana"] for mes in da_epoca)), max(maior, *(mes["mediana"] for mes in da_epoca))
    folga = max((maior - menor) * 0.06 or maior * 0.1, 2 * math.ulp(maior))  # nos menores floats, 10% pode ser zero
    minimo, maximo = max(menor - folga, 0), min(maior + folga, sys.float_info.max)
    marcas = marcas_redondas(minimo, maximo)
    rotulos_do_eixo = [preco_no_eixo(valor) for valor in marcas]
    esquerda = _margem_esquerda(rotulos_do_eixo, 72)
    rotulo = preco(pontos[-1]["mediana"])
    acaba_antes = pontos[-1]["mes"] != da_epoca[-1]["mes"]  # falta corrigir o fim da linha: o rótulo diz de que mês é o valor
    largura_direita = max(_largura_do_texto(rotulo, forte=True),
                          _largura_do_texto(f"em {mes_e_ano(pontos[-1]['mes'])}") if acaba_antes else 0.0)
    fim = DIREITA - 9 - largura_direita  # o rótulo do último mês fica à direita da linha, sem cobri-la
    primeiro, ultimo = _indice_do_mes(da_epoca[0]["mes"]), _indice_do_mes(da_epoca[-1]["mes"])

    def x(mes: str) -> float:
        return esquerda + (_indice_do_mes(mes) - primeiro) / (ultimo - primeiro) * (fim - esquerda)

    def y(valor: float) -> float:
        return BASE - (valor - minimo) / (maximo - minimo) * (BASE - TOPO)

    def linha(lista: list[dict]) -> str:
        return " ".join(f'{x(m["mes"]):.1f},{y(m["mediana"]):.1f}' for m in lista)

    nome = f"g{numero_do_grupo}e"
    contorno = " ".join([f'{x(m["mes"]):.1f},{y(m["q3"]):.1f}' for m in pontos]
                        + [f'{x(m["mes"]):.1f},{y(m["q1"]):.1f}' for m in reversed(pontos)])
    titulo = "Mediana mensal do preço unitário" + (f", corrigida pelo IPCA para {mes_e_ano(referencia)}" if corrigido else "")
    ao_fundo = " A linha cinza é a mediana em valores da época." if corrigido else ""
    partes = [f'<svg class="grafico" viewBox="0 0 {LARGURA} {ALTURA}" role="img" aria-labelledby="{nome}t {nome}d">'
              f'<title id="{nome}t">{titulo}</title>'
              f'<desc id="{nome}d">Linha da mediana de {mes_e_ano(pontos[0]["mes"])} a {mes_e_ano(pontos[-1]["mes"])}, com a '
              f"faixa entre os quartis.{ao_fundo} A tabela logo abaixo traz os mesmos números.</desc>"]
    for valor, texto in zip(marcas, rotulos_do_eixo):
        partes.append(f'<line class="grade" x1="{esquerda}" x2="{DIREITA}" y1="{y(valor):.1f}" y2="{y(valor):.1f}"/>'
                      f'<text x="{esquerda - 6}" y="{y(valor) + 4:.1f}" text-anchor="end">{e(texto)}</text>')
    partes.append(f'<polygon class="quartis" points="{contorno}"/>'
                  + (f'<polyline class="linha epoca" points="{linha(da_epoca)}"/>' if corrigido else "")
                  + f'<polyline class="linha" points="{linha(pontos)}"/>')
    na_epoca = {mes["mes"]: mes for mes in da_epoca}
    for mes in pontos:
        visivel = len(pontos) <= PONTOS_VISIVEIS or mes is pontos[-1]
        antes = f', na época {e(preco(na_epoca[mes["mes"]]["mediana"]))}' if corrigido else ""
        partes.append(f'<circle class="{"ponto" if visivel else "alvo"}" cx="{x(mes["mes"]):.1f}" cy="{y(mes["mediana"]):.1f}" '
                      f'r="{4.5 if visivel else 6}"><title>{mes_e_ano(mes["mes"])}: mediana {e(preco(mes["mediana"]))}{antes}, metade entre '
                      f'{e(preco(mes["q1"]))} e {e(preco(mes["q3"]))}, {inteiro(mes["precos"])} preços</title></circle>')
    altura, de_que_mes = y(pontos[-1]["mediana"]) + 4, ""
    if acaba_antes:
        altura = min(altura, BASE - 18)  # o mês vai embaixo do valor, sem encostar no eixo
        de_que_mes = f'<text x="{fim + 9:.1f}" y="{altura + 14:.1f}">em {mes_e_ano(pontos[-1]["mes"])}</text>'
    partes.append(f'<text class="forte" x="{fim + 9:.1f}" y="{altura:.1f}">{e(rotulo)}</text>{de_que_mes}'
                  f'<line class="eixo" x1="{esquerda}" x2="{DIREITA}" y1="{BASE}" y2="{BASE}"/>'
                  f'<text x="{esquerda}" y="{BASE + 18}">{mes_e_ano(da_epoca[0]["mes"])}</text>'
                  f'<text x="{fim:.1f}" y="{BASE + 18}" text-anchor="end">{mes_e_ano(da_epoca[-1]["mes"])}</text></svg>')
    legenda = (f'<p class="legenda"><span>corrigida pelo IPCA para {mes_e_ano(referencia)}</span><span class="epoca">valor da época</span></p>'
               if corrigido else "")
    valores = ("Área clara e linha azul em valores corrigidos." if corrigido else "Valores da época, sem correção pela inflação.")
    return (f'<figure><h4>Evolução</h4>{legenda}{"".join(partes)}<figcaption>Linha: mediana do mês. Área clara: do primeiro ao terceiro '
            f"quartil. Só meses com {MINIMO_POR_MES} preços ou mais. {valores}</figcaption></figure>"
            + equivalente(em_tabela))


def grafico_de_parcelas(nome: str, titulo: str, partes: list[tuple[str, int, int]], legenda: str) -> str:
    """Barras deitadas de uma cor só, cada uma sobre o trilho do seu total. `partes` traz rótulo, registros e total."""
    altura_da_linha, espessura = 48, 10
    svg = [f'<svg class="grafico parcelas" viewBox="0 0 {LARGURA} {altura_da_linha * len(partes)}" role="img" aria-labelledby="{nome}t {nome}d">'
           f'<title id="{nome}t">{e(titulo)}</title><desc id="{nome}d">'
           + "; ".join(f"{e(rotulo)}: {de_um_total(quantos, total)}" for rotulo, quantos, total in partes)
           + ". A tabela logo abaixo traz os mesmos números.</desc>"]
    for indice, (rotulo, quantos, total) in enumerate(partes):
        y = indice * altura_da_linha
        svg.append(f'<text class="rotulo" x="0" y="{y + 16}">{e(rotulo)}</text>'
                   f'<text class="forte" x="{LARGURA}" y="{y + 16}" text-anchor="end">{de_um_total(quantos, total)}</text>'
                   f'<rect class="trilho" x="0" y="{y + 24}" width="{LARGURA}" height="{espessura}"/>')
        if quantos:
            largura = max(quantos / total * LARGURA, 2)
            raio = min(4.0, largura / 2)
            svg.append(f'<path class="barra" d="M0 {y + 24}h{largura - raio:.1f}q{raio:.1f} 0 {raio:.1f} {raio:.1f}v{espessura - 2 * raio:.1f}'
                       f'q0 {raio:.1f} {-raio:.1f} {raio:.1f}H0z"><title>{e(rotulo)}: {inteiro(quantos)} de {inteiro(total)} registros'
                       "</title></path>")
    linhas = [[e(rotulo), inteiro(quantos), inteiro(total), de_um_total(quantos, total)] for rotulo, quantos, total in partes]
    return (f'<figure>{"".join(svg)}</svg></figure>'
            + equivalente(tabela([titulo, "Registros", "De um total de", "Parcela"], linhas, legenda, (1, 2, 3))))


# ---------- página do material ----------

def selo(texto: str, destino: str = "", classe: str = "") -> str:
    classes = f'selo {classe}'.strip()
    return (f'<a class="{classes}" href="../metodologia.html#{destino}">{e(texto)}</a>' if destino
            else f'<span class="{classes}">{e(texto)}</span>')


def _fornecedor(nome: str, documento: str) -> str:
    """Razão social com o CNPJ e o link para a página, na lista de fornecedores. Só recebe quem tem nome, e todos eles têm página."""
    texto = e(nome)
    return (f'<a href="fornecedor/{documento}.html">{texto}</a>' if perfil.codigo_valido(documento) else texto) \
        + f"<small>CNPJ {e(cnpj(documento))}</small>"


O_NOME_ESTA_NA_PAGINA_DELE = '<p class="nota">O nome de cada empresa está na página dela, pelo CNPJ.</p>'


def _pelo_cnpj(documento: str) -> str:
    """Nas páginas de material e de órgão, que os buscadores leem, o fornecedor aparece só pelo CNPJ: a razão social pode ter o sobrenome
    dos sócios, e fica na página dele, que é `noindex`."""
    texto = f"CNPJ {e(cnpj(documento))}"
    return f'<a href="../fornecedor/{documento}.html">{texto}</a>' if perfil.codigo_valido(documento) else texto


def _traz_a_razao_social(marca: str | None, fornecedor: dict | None) -> bool:
    """A marca traz inteira a razão social de quem vendeu, sem contar acento, caixa e pontuação. Um nome de uma palavra só é tratado como marca."""
    nome, texto = (" ".join(re.findall(r"[A-Z0-9]+", sem_acentos(valor or "").upper()))
                   for valor in ((fornecedor or {}).get("nome"), marca))
    return " " in nome and f" {nome} " in f" {texto} "


def _partes_da_compra(compra: dict) -> dict[str, str]:
    """As células de uma compra que as páginas do material, do órgão e do fornecedor têm em comum. Na do fornecedor, ele não se repete."""
    link = origem(compra["link"])
    quando = data(compra["data"])
    selos = []
    if compra["valor_atipico"]:
        selos.append(selo("valor atípico", "valor-atipico", "atipico"))
    if compra["unidade_a_conferir"]:
        selos.append(selo("unidade a conferir", "unidade-a-conferir"))
    if compra["criterio"] != precos.PRECO_UNITARIO:
        selos.append(selo(compra["criterio"], "criterio"))
    if compra.get("outro_patamar"):
        selos.append(selo("outro patamar", "patamares"))
    fornecedor = compra.get("fornecedor")
    quem = "" if fornecedor is None else (_pelo_cnpj(fornecedor["documento"]) if fornecedor["classe"] == p.PESSOA_JURIDICA
                                          else e(fornecedor["classe"]))
    marca = ('<a href="../metodologia.html#marca-omitida">omitida</a>' if compra["marca_omitida"]
             else "nome do fornecedor" if _traz_a_razao_social(compra["marca"], fornecedor) else e(compra["marca"]) or "não informada")
    rotulo = e(f"{quando} — abrir compra no Compras.gov.br")
    return {"quando": (f'<a href="{e(link)}" rel="noopener noreferrer" aria-label="{rotulo}">{quando}</a>' if link
                       else f"{quando}<small>sem link</small>"),
            "preco": e(preco(compra["preco"])) + "".join(f"<br>{s}" for s in selos), "quantidade": e(numero(compra["quantidade"])),
            "fornecedor": quem, "marca": marca}


def _quem_comprou(compra: dict) -> str:
    lugar = " / ".join(parte for parte in (compra["municipio"], compra["uf"]) if parte)
    esfera = ESFERAS.get(compra["esfera"], "esfera não informada")
    return e(compra["orgao"] or "não informado") + f"<small>{e(', '.join(parte for parte in (lugar, esfera) if parte))}</small>"


def _linha_da_compra(compra: dict) -> list[str]:
    partes = _partes_da_compra(compra)
    return [partes["quando"], partes["preco"], partes["quantidade"], _quem_comprou(compra), partes["fornecedor"], partes["marca"]]


def _quem_fornece(lista: dict) -> str:
    total = lista["precos"]

    def parte(item: dict) -> str:
        return parcela(item["precos"] / total if total else item["parcela"])

    linhas = [[_pelo_cnpj(f["documento"])
               + (f'<small>{e(f["ressalva"])}</small>' if f.get("ressalva") else ""),
               inteiro(f["precos"]), parte(f)] for f in lista["com_nome"]]
    demais = lista["demais_com_nome"]
    if demais:
        linhas.append([f'outras pessoas jurídicas ({inteiro(demais["fornecedores"])})', inteiro(demais["precos"]),
                       parte(demais)])
    linhas += [[f'{e(f["classe"])} ({inteiro(f["fornecedores"])})', inteiro(f["precos"]), parte(f)]
               for f in lista["sem_nome"]]
    nota = O_NOME_ESTA_NA_PAGINA_DELE if lista["com_nome"] else ""
    if demais or lista["sem_nome"]:
        nota += ('<p class="nota">Entre parênteses, quantos fornecedores diferentes a linha soma. '
                 '<a href="../metodologia.html#fornecedores">Por que alguns não têm CNPJ</a>.</p>')
    return (f'<div><h4>Quem fornece</h4>{nota}'
            + tabela(["Fornecedor", "Preços", "Parcela dos preços"], linhas,
                     f'{plural(lista["fornecedores"], "fornecedor diferente", "fornecedores diferentes")} em '
                     f'{plural(lista["precos"], "preço", "preços")}', (1, 2)) + "</div>")


def _fora_das_estatisticas(fora: dict) -> str:
    if not fora:
        return ""
    partes = ", ".join(f"{inteiro(quantos)} com {e(motivo)}" for motivo, quantos in fora.items())
    return (f'<p class="nota">Fora das contas acima: {partes}. Esses registros continuam na lista de compras e no CSV. '
            '<a href="../metodologia.html#criterio">Por que ficam fora</a>.</p>')


def _datas_dos_precos(periodo: list[str] | None) -> str:
    if not periodo:
        return "sem data informada"
    inicio, fim = map(data, periodo)
    return inicio if inicio == fim else f"{inicio} a {fim}"


def _cobertura(grupo: dict) -> str:
    cobertura = grupo.get("cobertura")
    if not cobertura:
        return ""
    partes = [plural(cobertura["unidades"], "unidade compradora identificada", "unidades compradoras identificadas")]
    if cobertura["periodo"]:
        partes.append(_datas_dos_precos(cobertura["periodo"]))
    for campo, motivo in (("sem_uasg", "sem código válido de unidade compradora"), ("sem_data", "sem data")):
        if n := cobertura[campo]:
            partes.append(f'{plural(n, "preço", "preços")} {motivo}')
    return f'<p class="nota">Preços da época · {e(" · ".join(partes))}</p>'


def _numeros(grupo: dict, referencia: str | None = None) -> str:
    resumo = grupo["resumo"]
    itens = [("Mediana da época" if referencia else "Mediana", preco(resumo["mediana"]), " class=\"principal\"")]
    if resumo["q1"] is not None:
        itens.append(("Metade dos preços fica entre", f'{preco(resumo["q1"])} e {preco(resumo["q3"])}', ""))
    itens += [("Menor e maior", f'{preco(resumo["minimo"])} e {preco(resumo["maximo"])}', ""),
              ("Preços usados", inteiro(resumo["precos"]), "")]
    if grupo["valores_atipicos"] is not None:
        itens += [("Valores atípicos", inteiro(grupo["valores_atipicos"]), ""),
                  ("Unidade a conferir", inteiro(grupo["unidades_a_conferir"]), "")]
    return '<dl class="numeros">' + "".join(f"<div{classe}><dt>{nome}</dt><dd>{e(valor)}</dd></div>"
                                            for nome, valor, classe in itens) + "</dl>"


def _vezes(razao: float) -> str:
    """Quantas vezes, sem casas a partir de dez e sem zero sobrando."""
    return f"{inteiro(round(razao)) if razao >= 9.95 else numero(round(razao, 1))} vezes"


def _aviso_da_dispersao(grupo: dict) -> str:
    """Por que a mediana do grupo pode não servir: os preços estão em dois patamares, ou a faixa deles é larga demais."""
    aviso, dois, resumo = grupo.get("aviso"), grupo.get("patamares"), grupo["resumo"]
    como = '<a href="../metodologia.html#patamares">Como o aviso é calculado</a>.</p>'
    if aviso == precos.DOIS_PATAMARES:
        baixo, alto = dois["baixo"], dois["alto"]
        razao = razao_finita(alto["mediana"], baixo["mediana"])
        return (f'<p class="aviso"><strong>Dois patamares de preço:</strong> {inteiro(baixo["precos"])} preços em torno de '
                f'{e(preco(baixo["mediana"]))} e {inteiro(alto["precos"])} em torno de {e(preco(alto["mediana"]))}'
                f'{f", {_vezes(razao)} o primeiro" if razao else ""}. Pode ser a caixa lançada como unidade ou produtos diferentes com o '
                "mesmo código. A mediana e a faixa do grupo juntam os dois. As compras do patamar com menos preços levam o selo "
                f"“outro patamar”. {como}")
    if aviso == precos.FAIXA_LARGA:
        razao = razao_finita(resumo["q3"], resumo["q1"])
        return (f'<p class="aviso"><strong>Faixa larga:</strong> metade dos preços vai de {e(preco(resumo["q1"]))} a '
                f'{e(preco(resumo["q3"]))}{f", {_vezes(razao)} o primeiro valor" if razao else ""}. O grupo pode juntar unidades ou produtos '
                f"diferentes com o mesmo código, e a mediana sozinha diz pouco. {como}")
    return ""


def _selo_da_dispersao(medidas: dict) -> str:
    return f'<br>{selo(medidas["aviso"], "patamares")}' if medidas.get("aviso") else ""


def _numeros_corrigidos(corrigido: dict, referencia: str) -> str:
    """As mesmas contas em valores do mês de referência, e quantos preços ficaram fora delas."""
    resumo, fora = corrigido["resumo"], sem_correcao(corrigido["sem_correcao"])
    if not resumo:
        return f'<h4>Corrigidos pelo IPCA para {mes_e_ano(referencia)}</h4><p class="nota">Nenhum preço tem correção: {fora}.</p>'
    itens = [("Mediana corrigida", preco(resumo["mediana"]), ' class="principal"')]
    if resumo["q1"] is not None:
        itens.append(("Metade fica entre", f'{preco(resumo["q1"])} e {preco(resumo["q3"])}', ""))
    itens += [("Menor e maior", f'{preco(resumo["minimo"])} e {preco(resumo["maximo"])}', ""),
              ("Preços corrigidos", inteiro(resumo["precos"]), "")]
    return (f'<h4>Corrigidos pelo IPCA para {mes_e_ano(referencia)}</h4><dl class="numeros">'
            + "".join(f"<div{classe}><dt>{nome}</dt><dd>{e(valor)}</dd></div>" for nome, valor, classe in itens) + "</dl>"
            + (f'<p class="nota">Sem correção: {fora}. Eles contam só nos valores da época.</p>' if fora else ""))


def _sem_referencia(quantos: dict[str, int]) -> str:
    motivos = ((varejo.FORA_DO_PERIODO, "de mês que a série da ANP não tem"),
               (varejo.POUCOS_POSTOS, f"de mês e UF com menos de {varejo.MINIMO_DE_POSTOS} postos pesquisados"),
               (varejo.SEM_DATA_OU_UF, "sem a data ou a UF da compra"))
    partes = [f"{inteiro(quantos[motivo])} {texto}" for motivo, texto in motivos if quantos[motivo]]
    return " e ".join([", ".join(partes[:-1]), partes[-1]] if len(partes) > 1 else partes)


def _de_a(valores: list[int], singular: str, varios: str) -> str:
    menor, maior = min(valores), max(valores)
    return plural(menor, singular, varios) if menor == maior else f"de {inteiro(menor)} a {plural(maior, singular, varios)}"


def _razao_com_a_bomba(valor: float) -> str:
    return f"{valor:.2f}".replace(".", ",") if valor >= 0.005 else "menos de 0,01"


def _referencia_de_varejo(anp: dict, procedencia: dict, com_ipca: bool) -> str:
    """As compras do grupo ao lado do preço de bomba do mesmo mês e da mesma UF. Diz a distância, sem dizer o que ela significa."""
    produto, unidade = PRODUTOS_DA_ANP[anp["produto"]], anp["unidade"]
    partes = ['<section class="varejo"><h4>Referência de varejo (ANP)</h4><p class="nota">Preço de bomba que a ANP pesquisa em postos: '
              f'{e(produto)}, por {e(unidade)}. É o que o consumidor paga no varejo. Não é teto, nem preço de atacado, nem de licitação. '
              '<a href="../metodologia.html#anp">Como a comparação é feita</a>.</p>']
    if not anp["unidade_compativel"]:
        return partes[0] + ('<p>A unidade deste grupo não corresponde à que a ANP pesquisa, ou não foi informada. '
                            f'{plural(anp["precos"], "preço fica", "preços ficam")} sem referência.</p></section>')
    razao, usadas, fora = anp["razao"], anp["referencias"], _sem_referencia(anp["sem_referencia"])
    itens = [("Preços comparados", f'{inteiro(anp["comparados"])} de {inteiro(anp["precos"])}', "")]
    if razao:
        itens = [("Preço da compra ÷ mediana da ANP", _razao_com_a_bomba(razao["mediana"]), ' class="principal"'),
                 ("Metade fica entre", f'{_razao_com_a_bomba(razao["q1"])} e {_razao_com_a_bomba(razao["q3"])}', ""), *itens]
    if usadas:
        medianas = [referencia["mediana"] for referencia in usadas]
        itens.append(("Medianas da ANP usadas", preco(medianas[0]) if min(medianas) == max(medianas) else
                      f"{preco(min(medianas))} a {preco(max(medianas))}", ""))
    partes.append('<dl class="numeros">' + "".join(
        f"<div{classe}><dt>{nome}</dt><dd>{e(valor)}</dd></div>" for nome, valor, classe in itens) + "</dl>")
    if razao:
        partes.append('<p class="nota">1 é o mesmo preço da mediana de bomba no mês e na UF da compra.'
                      + (" Os dois lados são valores da época, sem correção pelo IPCA." if com_ipca else "") + "</p>")
    elif usadas:
        partes.append(f'<p class="nota">Com menos de {varejo.MINIMO_DE_COMPARACOES} preços comparados, a razão não é calculada.</p>')
    if fora:
        partes.append(f'<p class="nota">Sem referência: {fora}.</p>')
    primeiro, ultimo = mes_e_ano(procedencia["mes_min"]), mes_e_ano(procedencia["mes_max"])
    periodo = primeiro if primeiro == ultimo else f"{primeiro} a {ultimo}"
    tamanhos = ("" if not usadas else f' Cada referência usada tem {_de_a([r["postos"] for r in usadas], "posto", "postos")} e '
                f'{_de_a([r["coletas"] for r in usadas], "coleta", "coletas")}.')
    partes.append(f'<p class="nota">Série da ANP de {periodo}, baixada em {data(procedencia["coletado_em"])}.{tamanhos}</p>')
    if usadas:
        linhas = [[mes_e_ano(r["mes"]), e(r["uf"]), inteiro(r["precos"]), e(preco(r["mediana"])), f'{e(preco(r["q1"]))} a {e(preco(r["q3"]))}',
                   inteiro(r["postos"]), inteiro(r["coletas"])] for r in usadas[:REFERENCIAS_NA_PAGINA]]
        legenda = (f"As {REFERENCIAS_NA_PAGINA} mais recentes de {inteiro(len(usadas))}; todas no JSON"
                   if len(usadas) > REFERENCIAS_NA_PAGINA else "Por mês e UF da compra")
        partes.append('<details class="equivalente"><summary>Ver as referências usadas</summary>' + tabela(
            ["Mês", "UF", "Compras", "Mediana da ANP", "Metade das coletas", "Postos", "Coletas"], linhas, legenda, (2, 3, 4, 5, 6)) + "</details>")
    return "".join(partes) + "</section>"


def _texto_da_faixa(faixa: list[float | None]) -> str:
    """Os limites da regra. O que não cabe em reais fica de fora: nenhum preço passa dele."""
    lados = zip(("abaixo de", "acima de"), faixa)
    return " ou ".join(f"{lado} {preco(limite)}" for lado, limite in lados if limite is not None)


def _grupo(codigo: dict, grupo: dict, numero_do_grupo: int, identificador: str, referencia: str | None = None,
           anp: dict | None = None) -> str:
    """Um código numa unidade: contas, gráficos, estados, fornecedores e compras."""
    resumo = grupo["resumo"]
    valor = (f'<span class="valor">mediana {e(preco(resumo["mediana"]))}</span>' if resumo
             else '<span class="valor">sem preço comparável</span>')
    partes = [f'<details class="grupo" id="{e(identificador)}"{" open" if numero_do_grupo == 1 else ""}>'
              f'<summary><h3>{int(codigo["codigo"])}, {e(grupo["unidade"])}</h3>{valor}'
              + (f'<span class="descricao">{e(codigo["descricao"])}</span>' if codigo["descricao"] else "")
              + '</summary><div class="dentro">']
    if resumo:
        partes.append(_numeros(grupo, referencia))
        partes.append(_aviso_da_dispersao(grupo))
        partes.append(_cobertura(grupo))
        if referencia:
            partes.append(_numeros_corrigidos(grupo["corrigido"], referencia))
        faixa = grupo["faixa_da_regra"]
        if faixa and grupo["valores_atipicos"]:
            partes.append(f'<p class="nota">Aqui, valor atípico é o que fica {e(_texto_da_faixa(faixa))}'
                          f'{", em valores da época" if referencia else ""}. <a href="../metodologia.html#valor-atipico">A regra e as causas possíveis</a>.</p>')
        elif not faixa:
            partes.append(f'<p class="nota">Com menos de {MINIMO_PARA_REGRA} preços, as marcas de valor atípico e de unidade a '
                          "conferir não são calculadas.</p>")
    partes.append(_fora_das_estatisticas(grupo["fora_das_estatisticas"]))
    if "anp" in grupo:
        partes.append(_referencia_de_varejo(grupo["anp"], anp, referencia is not None))
    if grupo["distribuicao"]:
        partes.append(f'<div class="par"><div>{grafico_da_distribuicao(grupo, numero_do_grupo, referencia)}</div>'
                      f"<div>{grafico_da_evolucao(grupo, numero_do_grupo, referencia)}</div></div>")
    if resumo:
        ufs = [[e(uf["uf"] or "sem UF"), inteiro(uf["precos"]), e(preco(uf["mediana"]))] for uf in grupo["por_uf"]]
        partes.append(f'<div class="par">{_quem_fornece(grupo["quem_fornece"])}<div><h4>Por estado</h4>'
                      + tabela(["UF", "Preços", "Mediana"], ufs, "Estado do órgão que comprou" + (", em valores da época" if referencia else ""), (1, 2)) + "</div></div>")
    compras = grupo["compras_recentes"]
    legenda = (f'As {len(compras)} compras mais recentes de {inteiro(grupo["registros"])}; a data abre o registro original'
               if grupo["registros"] > len(compras) else "Todas as compras do grupo; a data abre o registro original")
    partes.append("<h4>Compras</h4>" + tabela(
        ["Compra", "Preço unitário", "Quantidade", "Quem comprou", "Fornecedor", "Marca"],
        [_linha_da_compra(compra) for compra in compras], legenda, (1, 2), "larga", (3, 4, 5)))
    return "".join(partes) + "</div></details>"


def _cobertura_do_material(material: dict) -> str:
    """Quanto do que a fonte tem está na página, quando a fonte informou o total."""
    na_fonte = material["registros_na_fonte"]
    if na_fonte is not None:
        if material["registros"] >= na_fonte:
            return ""
        return (f'<p class="aviso">Carga parcial: esta página usa {inteiro(material["registros"])} dos {inteiro(na_fonte)} '
                "registros que a fonte informa para o material.</p>")
    codigos = [codigo for codigo in material["codigos"] if codigo["registros_na_fonte"] is not None]
    incompletos = [f'{inteiro(c["registros"])} dos {inteiro(c["registros_na_fonte"])} registros do código {int(c["codigo"])}'
                   for c in codigos if c["registros"] < c["registros_na_fonte"]]
    detalhe = f" Ela usa {', '.join(incompletos)}." if incompletos else ""
    return ('<p class="aviso">Carga parcial: a coleta desta página foi feita por código, e o material pode ter outros códigos que '
            f"não estão aqui.{detalhe}</p>")


def _mantidas(conteudo: dict) -> dict | None:
    """As contagens das classes mantidas de uma publicação anterior; None se tudo é da mesma coleta."""
    anterior = conteudo.get("versao_anterior")
    return anterior if anterior and anterior["classes"] else None


def procedencia_do(conteudo: dict, coleta: str) -> str:
    periodo = conteudo["periodo"]
    compras = f' Compras de {data(periodo[0])} a {data(periodo[1])}.' if periodo else ""
    cadastro = conteudo["cadastro_do_cnpj"]
    receita = f" Fornecedores conferidos no cadastro do CNPJ de {mes_e_ano(cadastro)}." if cadastro else ""
    if not cadastro and conteudo.get("cadastros_do_cnpj"):
        meses = " ou ".join(mes_e_ano(mes) for mes in conteudo["cadastros_do_cnpj"])
        receita = f" Fornecedores conferidos no cadastro do CNPJ de {meses}, conforme a classe."
    return f'Fonte: {e(conteudo["fonte"])}.{compras} Última coleta: {data(coleta)}.{receita}'


def _de_quando(periodo: list[str] | None) -> str:
    """Os meses da primeira e da última compra, para uma frase curta, ou nada se nenhuma tem data."""
    return f" de {mes_e_ano(periodo[0])} a {mes_e_ano(periodo[1])}" if periodo else ""


def _aviso_do_ipca(ipca: dict, raiz: str = "../") -> str:
    """O mês de referência e quantos dos preços usados foram corrigidos."""
    corrigidos, fora = ipca["precos_corrigidos"], sem_correcao(ipca["sem_correcao"])
    total = corrigidos + sum(ipca["sem_correcao"].values())
    if not total:
        return ""
    resto = f" Os outros continuam só com o valor da época: {fora}." if fora else ""
    if corrigidos == total:
        quantos = "O único preço usado nas contas tem" if total == 1 else f"Os {inteiro(total)} preços usados nas contas têm"
    else:
        quantos = f'De {plural(total, "preço usado", "preços usados")} nas contas, {plural(corrigidos, "tem", "têm")}'
    return (f'<p>Preços corrigidos pelo IPCA para <strong>{mes_e_ano(ipca["referencia"])}</strong>, ao lado dos valores da época. '
            f'{quantos} correção.{resto} <a href="{raiz}metodologia.html#ipca">Como a correção é feita</a>.</p>')


def _filtros(pdm: str) -> str:
    return f'''<details hidden class="filtros" data-pdm="{e(pdm)}" data-pares="{orgaos.MINIMO_DE_PARES}"
data-faixa="{orgaos.FAIXA_MAXIMA}" data-precos="{orgaos.MINIMO_DE_PRECOS_DOS_PARES}" data-quartis="{MINIMO_PARA_QUARTIS}"><summary>Filtrar preços</summary>
<p>Preços da época. Os limites incluem as duas pontas. Ao preencher um filtro, ficam de fora as compras
sem essa informação. As tabelas abaixo continuam com o conjunto completo.</p>
<p>A comparação usa preços com unidade confiável. Só é possível selecionar órgãos com UASG de seis dígitos.</p>
<form hidden>
<label class="inteira">Procurar produto por descrição ou código<input type="search" name="procura" autocomplete="off" spellcheck="false" maxlength="100"></label>
<label class="inteira">Produto<select name="produto" aria-describedby="escolhido"></select></label>
<p class="nota inteira" id="escolhido"></p>
<label>Unidade<select name="unidade"></select></label>
<label>Região da compra<select name="regiao"><option value="">Todas</option>
<option value="AC AM AP PA RO RR TO">Norte</option><option value="AL BA CE MA PB PE PI RN SE">Nordeste</option>
<option value="DF GO MS MT">Centro-Oeste</option><option value="ES MG RJ SP">Sudeste</option>
<option value="PR RS SC">Sul</option><option value="EX">Exterior</option></select></label>
<label>Compra desde<input type="date" name="de"></label><label>Até<input type="date" name="ate"></label>
<label>Quantidade mínima<input type="number" min="0" step="any" name="minimo"></label>
<label>Quantidade máxima<input type="number" min="0" step="any" name="maximo"></label>
<label>Comparar órgão (UASG)<select name="orgao"></select></label>
<button type="reset">Limpar filtros</button></form>
<p role="status">Carregando preços…</p></details>'''


def _combinacoes(material: dict) -> list[tuple[dict, dict, str]]:
    """Cada código e unidade do material, com o endereço dele, que não se repete. A primeira combinação de cada âncora fica com ela, e o
    desempate das outras pula as âncoras existentes: com UN, UN/ e UN 2, a de UN/ termina em "-3", porque "-2" é a de UN 2."""
    pares = [(codigo, grupo, ancora(codigo["codigo"], grupo["unidade"])) for codigo in material["codigos"] for grupo in codigo["unidades"]]
    ancoras, combinacoes = {base for _, _, base in pares}, []
    emitidos: set[str] = set()
    for codigo, grupo, base in pares:
        identificador, numero = base, 1
        while identificador in emitidos or (numero > 1 and identificador in ancoras):
            numero += 1
            identificador = f"{base}-{numero}"
        emitidos.add(identificador)
        combinacoes.append((codigo, grupo, identificador))
    return combinacoes


def _destinos_do_material(material: dict) -> dict[tuple[str, int, str], str]:
    """Endereço real de cada (pdm, código, unidade) do material, preservando o desempate de `_combinacoes`."""
    pdm = str(material["pdm"])
    return {
        (pdm, int(codigo["codigo"]), grupo["unidade"]): f"../material/{pdm}.html#{identificador}"
        for codigo, grupo, identificador in _combinacoes(material)
    }


def _descricao_da_combinacao(nome: str, grupo: dict) -> str:
    """Os preços de um código e unidade em uma frase. Com aviso de dispersão ela não traz a mediana: quem lê o resultado da busca não vê
    o aviso, que está na página."""
    aviso, resumo = grupo.get("aviso"), grupo["resumo"]
    if not resumo:
        precos_dele = f'nenhum preço comparável em {plural(grupo["registros"], "registro", "registros")}'
    elif aviso == precos.DOIS_PATAMARES:
        baixo, alto = grupo["patamares"]["baixo"], grupo["patamares"]["alto"]
        precos_dele = (f'{inteiro(baixo["precos"])} preços em torno de {preco(baixo["mediana"])} e {inteiro(alto["precos"])} em torno de '
                       f'{preco(alto["mediana"])}')
    elif aviso == precos.FAIXA_LARGA:
        precos_dele = f'metade dos preços vai de {preco(resumo["q1"])} a {preco(resumo["q3"])}, em {inteiro(resumo["precos"])} preços'
    else:
        precos_dele = f'mediana de {preco(resumo["mediana"])} em {plural(resumo["precos"], "preço", "preços")}'
        if resumo["q1"] is not None:
            precos_dele += f', metade deles de {preco(resumo["q1"])} a {preco(resumo["q3"])}'
    return f"{nome}: {precos_dele}. Compras públicas pelo Compras.gov.br, com o link das mais recentes."


def paginas_das_combinacoes(material: dict) -> dict[str, str]:
    """Uma página por código e unidade, só do material que passa de DETALHES_NA_PAGINA. São de todas, e não só das que ficaram fora da
    página do material: as com mais registros mudam de uma carga para outra, e o endereço de cada uma precisa continuar valendo."""
    combinacoes = _combinacoes(material)
    if len(combinacoes) <= DETALHES_NA_PAGINA:
        return {}
    referencia, pdm, paginas = material["ipca"]["referencia"] if "ipca" in material else None, material["pdm"], {}
    procedencia = procedencia_do(material, material["coleta"])
    for codigo, grupo, identificador in combinacoes:
        nome = f'{nome_do_material(pdm, material["nome"])}: código {int(codigo["codigo"])}, {grupo["unidade"]}'
        corpo = f'''<h1>{e(nome)}</h1>
<p class="guia">{plural(grupo["registros"], "registro de preço", "registros de preço")}. <a href="{pdm}.html#{e(identificador)}">Ver os outros
códigos e unidades deste material</a>.</p>
<p class="procedencia">{procedencia} Classe {classe_com_nome(material["classe"], material["nome_da_classe"])}; material (PDM) {pdm}.</p>
{_grupo(codigo, grupo, 1, identificador, referencia, material.get("anp"))}'''
        paginas[f"{pdm}-{identificador}.html"] = pagina(f"{nome} | {NOME}", corpo, raiz="../", scripts=("pagina.js",), procedencia=procedencia,
                                                      descricao=_descricao_da_combinacao(nome, grupo))
    return paginas


def pagina_do_material(material: dict) -> str:
    grupos, linhas, combinacoes, pdm = [], [], _combinacoes(material), material["pdm"]
    nome_dele = nome_do_material(pdm, material["nome"])
    referencia = material["ipca"]["referencia"] if "ipca" in material else None
    maiores = sorted(range(len(combinacoes)), key=lambda numero: (-combinacoes[numero][1]["registros"], numero))[:DETALHES_NA_PAGINA]
    descritos = set()
    for numero, (codigo, grupo, identificador) in enumerate(combinacoes):
        nome, resumo = f'{int(codigo["codigo"])}, {e(grupo["unidade"])}', grupo["resumo"]
        if numero in maiores:
            grupos.append(_grupo(codigo, grupo, len(grupos) + 1, identificador, referencia, material.get("anp")))
            endereco = f'<a href="#{e(identificador)}">{nome}</a>'
        else:  # a âncora fica na linha: as páginas de órgão e de fornecedor apontam para ela
            endereco = f'<a id="{e(identificador)}" href="{pdm}-{e(identificador)}.html">{nome}</a>'
        quartis = f'{e(preco(resumo["q1"]))} a {e(preco(resumo["q3"]))}' if resumo and resumo["q1"] is not None else "poucos preços"
        linhas.append([endereco + (f'<small>{e(codigo["descricao"])}</small>' if codigo["descricao"] and codigo["codigo"] not in descritos else ""),
                       inteiro(resumo["precos"]) if resumo else "0",
                       e(preco(resumo["mediana"])) + _selo_da_dispersao(grupo) if resumo else "sem preço comparável", quartis if resumo else ""])
        descritos.add(codigo["codigo"])
        if referencia:
            corrigido = grupo["corrigido"]["resumo"] if resumo else None
            linhas[-1].append(e(preco(corrigido["mediana"])) if corrigido else "sem correção" if resumo else "")
    procedencia = procedencia_do(material, material["coleta"])
    no_csv = material["linhas_no_csv"]
    csv_diz = ("com todos os registros" if no_csv == material["registros"] else
               f"com os {inteiro(no_csv)} registros mais recentes; todos estão no Parquet da classe, em "
               '<a href="../dados.html">Baixar dados</a>')
    unidades = plural(len(linhas), "combinação de código e unidade", "combinações de código e unidade")
    so_as_maiores = "" if len(grupos) == len(linhas) else (
        f'<p class="nota">As {len(grupos)} combinações com mais registros. As outras {inteiro(len(linhas) - len(grupos))} têm página própria, '
        "pelo código na tabela acima.</p>")
    cabecalho = ["Código e unidade", "Preços", "Mediana", "Metade fica entre", *([f"Mediana corrigida ({mes_e_ano(referencia)})"] if referencia else [])]
    corpo = f'''<h1>{e(nome_dele)}</h1>
<p class="guia">{plural(material["registros"], "registro de preço", "registros de preço")} em {unidades}. Preços só são comparados
dentro do mesmo código de catálogo e da mesma unidade de fornecimento.</p>
{_cobertura_do_material(material)}
<p class="procedencia">{procedencia} Classe {classe_com_nome(material["classe"], material["nome_da_classe"])}; material (PDM) {pdm}.</p>
<p>Baixar: <a href="../dados/csv/{pdm}.csv" download>planilha CSV</a> {csv_diz}; <a href="../dados/pdm/{pdm}.json" download>resumo em
JSON</a>.</p>
{_filtros(pdm) if material.get("filtros") else ""}
<h2>Preço por código e unidade</h2>
{_aviso_do_ipca(material["ipca"]) if referencia else ""}{tabela(cabecalho, linhas, "Preço unitário mediano; o código leva ao detalhe",
                                                                  tuple(range(1, len(cabecalho))))}
<h2>Detalhe de cada código e unidade</h2>
{so_as_maiores}{"".join(grupos)}'''
    descricao = (f'Quanto o poder público pagou por {nome_dele}: mediana e faixa de preços por código e unidade, em '
                 f'{plural(material["registros"], "registro de preço", "registros de preço")}{_de_quando(material["periodo"])}, com o link das compras recentes.')
    return pagina(f"{nome_dele}: preços pagos | {NOME}", corpo, raiz="../", scripts=("pagina.js", "filtros.js"), conexao=True,
                  procedencia=procedencia, descricao=descricao)


# ---------- demais páginas ----------

def _tabela_de_materiais(materiais: list[dict], legenda: str) -> str:
    return tabela(["Material", "Classe", "Códigos", "Registros"],
                  [[f'<a href="material/{m["pdm"]}.html">{e(nome_do_material(m["pdm"], m["nome"]))}</a>',
                    e(m["nome_da_classe"] or f'Classe {m["classe"]}'), inteiro(len(m["codigos"])),
                    inteiro(m["registros"])] for m in materiais], legenda, (2, 3), texto=(0, 1))


def pagina_inicial(indice: dict) -> str:
    materiais = indice["materiais"]
    maiores = sorted(materiais, key=lambda m: (-m["registros"], int(m["pdm"])))[:MAIORES_NA_INICIAL]
    periodo, mantidas = indice["periodo"], _mantidas(indice)
    de_antes = (f' {plural(mantidas["registros"], "registro é", "registros são")} de coletas anteriores, e cada página diz a data da '
                "coleta dela." if mantidas else "")
    corpo = f'''<h1>Quanto o poder público pagou por um material</h1>
<p class="guia">Mediana e faixa de preços por código e unidade, quem fornece, e o link das compras mais recentes.</p>
<div class="busca" role="search" id="caixa-de-busca" hidden>
<label for="busca">Buscar por nome do material ou código de catálogo</label>
<input type="search" id="busca" autocomplete="off" spellcheck="false" maxlength="100" aria-describedby="situacao">
<p id="situacao" role="status"></p>
<ul class="achados" id="achados"></ul>
</div>
<noscript><p class="aviso">A busca precisa de JavaScript. Sem ele, use a <a href="materiais.html">lista de materiais</a>.</p></noscript>
<h2>O que está aqui e o que não está</h2>
<p>{COBERTURA}</p>
<p>Esta carga ainda é parcial: {plural(indice["registros"], "registro de preço", "registros de preço")} de
{plural(len(materiais), "material", "materiais")}{f", de compras feitas entre {data(periodo[0])} e {data(periodo[1])}" if periodo else ""}.
Cada página diz quanto falta. Última coleta concluída em <strong>{data(indice["coleta_fim"])}</strong>.{de_antes}
<a href="dados.html#novidades">O que mudou nesta carga</a>.</p>
<h2>Materiais com mais registros nesta carga</h2>
{_tabela_de_materiais(maiores, "O número de registros reflete o que já foi coletado, não o tamanho da compra")}
<p><a href="materiais.html">Ver os {inteiro(len(materiais))} materiais</a></p>'''
    descricao = (f'Quanto o poder público pagou por {plural(len(materiais), "material", "materiais")}, em '
                 f'{plural(indice["registros"], "registro", "registros")} do Compras.gov.br{_de_quando(periodo)}: mediana e faixa de preços por código e '
                 "unidade, quem fornece e o link das compras mais recentes.")
    return pagina(f"{NOME}: preços pagos por materiais", corpo, scripts=("busca.js",), conexao=True, atual="index.html",
                  procedencia=procedencia_do(indice, indice["coleta_fim"]), descricao=descricao)


def pagina_dos_materiais(indice: dict) -> str:
    # Quem não tem nome vai para o fim.
    materiais = sorted(indice["materiais"], key=lambda m: (*orgaos.ordem_alfabetica(m["nome"], ""), int(m["pdm"])))
    corpo = f'''<h1>Materiais</h1>
<p class="guia">Os {inteiro(len(materiais))} materiais desta carga, em ordem alfabética. O nome é o do catálogo do governo federal.</p>
{_tabela_de_materiais(materiais, "Materiais, classe do catálogo e registros coletados")}'''
    descricao = (f'Lista de {plural(len(materiais), "material", "materiais")} com preços de compras públicas, em ordem alfabética, com a classe do '
                 "catálogo do governo federal e o número de registros.")
    return pagina(f"Materiais | {NOME}", corpo, atual="materiais.html", procedencia=procedencia_do(indice, indice["coleta_fim"]),
                  descricao=descricao)


COLUNAS_EXPLICADAS = {
    "registro": "Chave única do registro na fonte", "item": "Identificador do item de compra; termina em * quando o número do item passa de 99.999",
    "compra": "Número da compra, com 17 dígitos; é o que abre o registro original", "codigo": "Código do material no catálogo",
    "pdm": "Padrão descritivo do material, que reúne códigos parecidos", "classe": "Classe do catálogo", "data": "Data da compra",
    "preco": "Preço unitário informado", "quantidade": "Quantidade informada",
    "unidade": "Unidade de fornecimento, com a capacidade da embalagem quando informada", "uf": "Estado do órgão que comprou, ou EX para órgão no exterior",
    "municipio": "Código do município do órgão", "uasg": "Código da unidade que comprou", "orgao": "Código do órgão",
    "esfera": "F federal, E estadual, M municipal, D distrital", "poder": "Poder do órgão, como vem da fonte",
    "marca": "Marca informada; vazia quando a fonte não informa ou quando foi omitida",
    "criterio": "Preço unitário, maior desconto ou critério não confirmado",
    "unidade_a_conferir": "Marca de unidade a conferir; vazia quando a regra não se aplica",
    "valor_atipico": "Marca de valor atípico; vazia quando a regra não se aplica",
    "fornecedor_classe": "Pessoa jurídica ou a classe de quem fica sem nome",
    "fornecedor_documento": "CNPJ, só de pessoa jurídica confirmada", "fornecedor_nome": "Razão social, só de pessoa jurídica confirmada"}


def _enumerar(partes: list[str]) -> str:
    return " e ".join([", ".join(partes[:-1]), partes[-1]] if len(partes) > 1 else partes)


def _com_sinal(diferenca: int, singular: str, varios: str) -> str:
    return f'{"+" if diferenca > 0 else "−"}{plural(abs(diferenca), singular, varios)}'


def _quantas_classes(entrada: dict) -> str:
    grupos = (("classes_novas", "classe nova", "classes novas"), ("classes_atualizadas", "classe atualizada", "classes atualizadas"),
              ("classes_que_sairam", "classe que saiu", "classes que saíram"))
    partes = [plural(len(entrada[campo]), singular, varios) for campo, singular, varios in grupos if entrada[campo]]
    return _enumerar(partes) or "nenhuma classe com registros"


def titulo_da_novidade(entrada: dict) -> str:
    return f'{data(entrada["atualizado_em"])}: {_quantas_classes(entrada)}'


def frases_da_novidade(entrada: dict) -> list[str]:
    """O que mudou no acervo e quais séries foram usadas, em texto."""
    antes, periodo, mantidas = entrada["versao_anterior"], entrada["periodo"], len(entrada["classes_mantidas"])
    registros, materiais = plural(entrada["registros"], "registro", "registros"), plural(entrada["materiais"], "material", "materiais")
    if antes and (antes["delta_registros"] or antes["delta_materiais"]):
        dos_registros = f'passou de {inteiro(antes["registros"])} para {registros}' if antes["delta_registros"] else f"continua com {registros}"
        dos_materiais = (f'{"" if antes["delta_registros"] else "passou "}de {inteiro(antes["materiais"])} para {materiais}'
                         if antes["delta_materiais"] else f"continua com {materiais}")
        frases = [f"O acervo {dos_registros} e {dos_materiais}."]
    else:
        frases = [f'O acervo {"continua com" if antes else "tem"} {registros} de {materiais}.']
    if mantidas:
        frases.append(plural(mantidas, "outra classe não foi coletada de novo e continua no site.",
                             "outras classes não foram coletadas de novo e continuam no site."))
    if periodo:
        frases.append(f"Compras de {data(periodo[0])} a {data(periodo[1])}.")
    if "ipca" in entrada:
        frases.append(f'Preços corrigidos pelo IPCA para {mes_e_ano(entrada["ipca"]["referencia"])}.')
    if "anp" in entrada:
        frases.append(f'Combustíveis ao lado dos preços de bomba da ANP de {mes_e_ano(entrada["anp"]["mes_min"])} a '
                      f'{mes_e_ano(entrada["anp"]["mes_max"])}.')
    return frases


def classes_da_novidade(entrada: dict) -> list[str]:
    """Uma linha de texto por classe coletada na rodada."""
    def linha(rotulo: str, classe: dict) -> str:
        quantos = f'{plural(classe["registros"], "registro", "registros")} de {plural(classe["materiais"], "material", "materiais")}'
        diferencas = [_com_sinal(classe[campo], singular, varios) for campo, singular, varios in (
            ("delta_registros", "registro", "registros"), ("delta_materiais", "material", "materiais")) if classe.get(campo)]
        if rotulo == "Saiu":
            quantos = f"a fonte não devolveu mais registros dela, e antes eram {inteiro(classe['registros'])}"
        elif "delta_registros" in classe:
            quantos += f' ({_enumerar(diferencas) or "sem mudança na contagem"})'
        return f'{rotulo}: classe {classe["classe"]}{", " + classe["nome"] if classe["nome"] else ""}, {quantos}.'

    return [linha(rotulo, classe) for campo, rotulo in (("classes_novas", "Nova"), ("classes_atualizadas", "Atualizada"),
                                                        ("classes_que_sairam", "Saiu")) for classe in entrada[campo]]


def _novidades(entradas: tuple[dict, ...]) -> str:
    """A seção de `dados.html`. Cada linha tem o endereço que o feed usa."""
    linhas = []
    for entrada in entradas:
        classes, antes = classes_da_novidade(entrada), entrada["versao_anterior"]
        mais = len(classes) - CLASSES_NA_NOVIDADE
        detalhe = "".join(f"<small>{e(classe)}</small>" for classe in classes[:CLASSES_NA_NOVIDADE]) + (
            f'<small>e mais {plural(mais, "classe", "classes")}, no arquivo</small>' if mais > 0 else "")
        diferenca = antes["delta_registros"] if antes else 0
        linhas.append([f'<span id="novidade-{e(entrada["id"])}">{data(entrada["atualizado_em"])}</span>',
                       e(_quantas_classes(entrada)) + detalhe,
                       inteiro(entrada["registros"]) + (f'<small>{_com_sinal(diferenca, "registro", "registros")}</small>' if diferenca else ""),
                       inteiro(entrada["materiais"])])
    return f'''<h2 id="novidades">Novidades</h2>
<p>O que mudou em cada publicação, da mais nova para a mais antiga. Para saber quando entram dados novos, assine o
<a href="feed.xml">feed Atom</a> em qualquer leitor de RSS ou Atom, sem cadastro. A mesma lista está em
<a href="dados/novidades.json">JSON</a>, com até {novidades.MAXIMO_DE_ENTRADAS} publicações.</p>
{tabela(["Coleta", "O que mudou", "Registros", "Materiais"], linhas, "A data é a do fim da coleta; a contagem é a do acervo inteiro", (2, 3),
        "compacta")}
'''


# Sem o endereço público do site, os identificadores usam um esquema próprio para isso (RFC 4151): um domínio de quem publica e um ano.
TAG_DO_FEED = "tag:matheuscavalcantef.github.io,2026:observatorio-compras-publicas"
_FORA_DO_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")  # o XML 1.0 não aceita nem escapado


def feed_de_novidades(entradas: tuple[dict, ...], url_base: str | None = None) -> str:
    """O histórico em Atom 1.0 (RFC 4287). O texto da fonte é escapado pela biblioteca e, no conteúdo em HTML, também antes dela."""
    raiz = f"{url_base}/" if url_base else ""

    def filho(pai: ElementTree.Element, nome: str, texto: str | None = None, **atributos: str) -> None:
        ElementTree.SubElement(pai, nome, atributos).text = None if texto is None else _FORA_DO_XML.sub("", texto)

    feed = ElementTree.Element("feed", {"xmlns": "http://www.w3.org/2005/Atom", "xml:lang": "pt-BR"})
    filho(feed, "id", f"{raiz}feed.xml" if url_base else TAG_DO_FEED)
    filho(feed, "title", TITULO_DO_FEED)
    filho(feed, "subtitle", "O que mudou em cada publicação dos preços pagos pelo poder público.")
    filho(feed, "updated", max(entrada["atualizado_em"] for entrada in entradas))
    filho(feed, "link", rel="self", type="application/atom+xml", href=f"{raiz}feed.xml")
    filho(feed, "link", rel="alternate", type="text/html", href=f"{raiz}dados.html#novidades")
    filho(ElementTree.SubElement(feed, "author"), "name", NOME)
    for entrada in entradas:
        da_entrada, endereco = ElementTree.SubElement(feed, "entry"), f'{raiz}dados.html#novidade-{entrada["id"]}'
        frases, classes = " ".join(frases_da_novidade(entrada)), classes_da_novidade(entrada)
        filho(da_entrada, "id", endereco if url_base else f'{TAG_DO_FEED}/novidade/{entrada["id"]}')
        filho(da_entrada, "title", titulo_da_novidade(entrada))
        filho(da_entrada, "updated", entrada["atualizado_em"])
        filho(da_entrada, "link", rel="alternate", type="text/html", href=endereco)
        filho(da_entrada, "summary", frases, type="text")
        lista = f'<ul>{"".join(f"<li>{e(classe)}</li>" for classe in classes)}</ul>' if classes else ""
        filho(da_entrada, "content", f"<p>{e(frases)}</p>{lista}", type="html")
    ElementTree.indent(feed, " ")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{ElementTree.tostring(feed, encoding="unicode")}\n'


def _dados_estruturados(manifesto: dict, parquet: list[dict], url_base: str) -> str:
    """O conjunto de dados em JSON-LD (schema.org), que é o que a busca de dados do Google lê. O navegador não executa este bloco, e a
    política de conteúdo não muda por causa dele. Ele não diz a licença: a fonte declara Creative Commons sem a versão."""
    periodo = manifesto["periodo"]
    classes = sorted({a["nome_da_classe"] or f'classe {int(a["classe"])}' for a in parquet})
    conjunto = {
        "@context": "https://schema.org", "@type": "Dataset", "name": "Preços pagos pelo poder público por materiais no Compras.gov.br",
        "description": (f'{plural(manifesto["registros"], "registro de preço", "registros de preço")} de compras públicas de materiais, por código do '
                        "catálogo, unidade de fornecimento, data, quantidade, órgão e fornecedor, com marcas de valor atípico e de unidade a conferir. "
                        f'Fornecedor que não é pessoa jurídica confirmada sai sem nome. Classes do catálogo: {"; ".join(classes)}.'),
        "url": f"{url_base}/dados.html", "inLanguage": "pt-BR", "isAccessibleForFree": True, "isBasedOn": FICHAS_DE_LICENCA["compras"],
        "spatialCoverage": "Brasil", "dateModified": manifesto["coleta_fim"][:10],
        **({"temporalCoverage": f"{periodo[0]}/{periodo[1]}"} if periodo else {}),
        "distribution": [{"@type": "DataDownload", "encodingFormat": "application/vnd.apache.parquet",
                          "contentUrl": f'{url_base}/{a["arquivo"]}'} for a in parquet]}
    texto = json.dumps(conjunto, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")  # um nome da fonte não fecha o bloco
    return f'<script type="application/ld+json">{texto}</script>\n'


def pagina_dos_dados(manifesto: dict, conciliacao: dict, entradas: tuple[dict, ...], url_base: str | None = None) -> str:
    parquet = [arquivo for arquivo in manifesto["arquivos"] if arquivo["arquivo"].endswith(".parquet")]
    linhas = [[classe_com_nome(a["classe"], a["nome_da_classe"]), "sem data" if a["ano"] == "sem-data" else e(a["ano"]),
               inteiro(a["registros"]), tamanho(a["bytes"]),
               f'<a href="{e(a["arquivo"])}" download="classe-{int(a["classe"])}-{e(a["ano"])}.parquet">baixar</a>'] for a in parquet]
    colunas = [[f"<code>{e(c['nome'])}</code>", e(COLUNAS_EXPLICADAS[c["nome"]]), e(c["tipo"])]
               for c in manifesto["colunas_do_parquet"]]
    classes = ""
    if _mantidas(manifesto):
        por_classe = [[classe_com_nome(c["classe"], c["nome_da_classe"]), inteiro(c["registros"]), data(c["coleta_fim"]),
                       mes_e_ano(c["cadastro_do_cnpj"]) if c["cadastro_do_cnpj"] else "não usado"] for c in manifesto["classes"]]
        classes = f'''<h2 id="classes">Classes</h2>
<p>Cada classe vem inteira de uma coleta só. As que não entraram na mais recente foram mantidas da publicação anterior.</p>
{tabela(["Classe", "Registros", "Coleta", "Cadastro do CNPJ"], por_classe, "Data da coleta e mês do cadastro de cada classe", (1,), texto=(0,))}
'''
    do_ipca = (f'''<p>A <a href="dados/ipca.json">série do IPCA</a> usada na correção vai até {mes_e_ano(manifesto["ipca"]["referencia"])}. O Parquet traz
só o preço da compra: para corrigir, multiplique pelo índice do último mês e divida pelo do mês da compra. O CSV já traz as duas colunas
prontas. <a href="metodologia.html#ipca">Como a correção é feita</a>.</p>
''' if "ipca" in manifesto else "")
    da_anp = (f'''<p>Os <a href="dados/anp.json">resumos dos preços de bomba da ANP</a>, por mês, UF e produto, vão de
{mes_e_ano(manifesto["anp"]["mes_min"])} a {mes_e_ano(manifesto["anp"]["mes_max"])}. Eles aparecem só nas páginas de
combustível, e o CSV e o Parquet não mudam por causa deles. <a href="metodologia.html#anp">Como a comparação é feita</a>.</p>
''' if "anp" in manifesto else "")
    corpo = f'''<h1>Baixar dados</h1>
<p class="guia">Todos os registros desta carga em Parquet, um arquivo por classe e ano da compra. Os arquivos já saem com os
fornecedores mascarados.</p>
<p>O <a href="dados/manifesto.json">manifesto</a> traz o tamanho e o SHA-256 de cada arquivo, para conferir o que você baixou.
A <a href="dados/conciliacao.json">conciliação</a> mostra, por material, que os {inteiro(conciliacao["registros_de_entrada"])}
registros coletados são os {inteiro(conciliacao["registros_gravados"])} gravados, com a mesma soma de preço vezes quantidade.
O CSV de cada material está na página dele. As <a href="#novidades">novidades</a> dizem o que mudou em cada publicação, e o
<a href="feed.xml">feed Atom</a> avisa quando entram dados novos.</p>
{do_ipca}{da_anp}{classes}<h2>Arquivos</h2>
{tabela(["Classe", "Ano", "Registros", "Tamanho", "Arquivo"], linhas, "Arquivos Parquet por classe e ano", (2, 3), texto=(0,))}
<h2>Colunas</h2>
{tabela(["Coluna", "O que é", "Tipo"], colunas, "Colunas dos arquivos Parquet")}
{_novidades(entradas)}'''
    descricao = ("Preços de compras públicas de materiais para baixar em Parquet, por classe do catálogo e ano, com o SHA-256 de cada arquivo, o que "
                 "cada coluna quer dizer e o que mudou em cada publicação.")
    pronta = pagina(f"Baixar dados | {NOME}", corpo, atual="dados.html", procedencia=procedencia_do(manifesto, manifesto["coleta_fim"]),
                    descricao=descricao)
    return _na_cabeca(pronta, _dados_estruturados(manifesto, parquet, url_base)) if url_base else pronta


def _dias(valor: float) -> str:
    return plural(round(valor), "dia", "dias")


def _indicadores(medida: dict) -> list[str]:
    """As células de um recorte, na ordem de COLUNAS_DA_QUALIDADE."""
    total, unidade, campos = medida["registros"], medida["unidade"], medida["campos"]
    return [inteiro(total), de_um_total(medida["criterio"]["preco_unitario"]["registros"], total),
            *(de_um_total(unidade[nome]["registros"], total) for nome in ("utilizavel", "a_conferir", "sem_unidade")),
            de_um_total(campos["capacidade"]["registros"], campos["capacidade"]["de"]),
            *(de_um_total(campos[nome]["registros"], total) for nome in ("data", "municipio", "marca"))]


COLUNAS_DA_QUALIDADE = ["Registros", "Critério confirmado", "Unidade utilizável", "Unidade a conferir", "Sem unidade",
                        "Capacidade da embalagem", "Data", "Município", "Marca"]


def _recorte(nome: str, linhas: list[tuple[str, dict]], legenda: str) -> str:
    """Uma tabela por recorte. Os nomes chegam escapados e na ordem alfabética ou do código, nunca na do resultado."""
    return tabela([nome, *COLUNAS_DA_QUALIDADE], [[rotulo, *_indicadores(medida)] for rotulo, medida in linhas], legenda,
                  tuple(range(1, 10)), "medidas")


def _idade_dos_registros(idade: dict) -> str:
    partes = []
    if idade["registros"]:
        partes.append(f'A compra mais recente já publicada tinha <strong>{_dias(idade["da_mais_recente"])}</strong> no dia da coleta.')
    if idade["mediana"] is not None:
        partes.append(f'Metade dos registros tinha até {_dias(idade["mediana"])}, e o mais antigo, {_dias(idade["da_mais_antiga"])}.')
    if idade["compras_depois_da_coleta"]:
        partes.append(f'{plural(idade["compras_depois_da_coleta"], "registro traz", "registros trazem")} uma data de compra posterior à '
                      "coleta, que não entra nesta conta.")
    return f'<p>{" ".join(partes) or "Nenhum registro desta carga traz a data da compra."}</p>'


def _comprador(uasg: str, nome: str | None, raiz: str = "", com_pagina: bool = True) -> str:
    """O nome da unidade compradora com o código, ou só o código, e o link para a página dela, se ela tiver uma."""
    texto = e(nome_da_unidade_compradora(uasg, nome))
    return (f'<a href="{raiz}orgao/{uasg}.html">{texto}</a>' if com_pagina and orgaos.codigo_valido(uasg) else texto) \
        + (f"<small>{e(uasg)}</small>" if nome else "")


def pagina_da_qualidade(qualidade: dict) -> str:
    geral, total = qualidade["geral"], qualidade["geral"]["registros"]
    criterio, unidade, campos = geral["criterio"], geral["unidade"], geral["campos"]
    do_criterio = grafico_de_parcelas("qc", "Critério de julgamento", [
        ("Preço unitário", criterio["preco_unitario"]["registros"], total),
        ("Não confirmado pela fonte", criterio["nao_confirmado"]["registros"], total),
        ("Maior desconto", criterio["maior_desconto"]["registros"], total)], "Registros por critério de julgamento")
    da_unidade = grafico_de_parcelas("qu", "Unidade de fornecimento", [
        ("Utilizável", unidade["utilizavel"]["registros"], total),
        ("Sem unidade", unidade["sem_unidade"]["registros"], total),
        ("A conferir", unidade["a_conferir"]["registros"], total)], "Registros por situação da unidade")
    dos_campos = grafico_de_parcelas("qp", "Campo", [
        (rotulo, campos[nome]["registros"], campos[nome].get("de", total)) for nome, rotulo in (
            ("data", "Data da compra"), ("uf", "UF"), ("municipio", "Município"), ("unidade", "Unidade"),
            ("capacidade", "Capacidade da embalagem"), ("marca", "Marca"))], "Registros com cada campo preenchido")
    compradoras = sorted(qualidade["por_unidade_compradora"], key=lambda c: (-c["registros"], c["uasg"]))[:COMPRADORAS_NA_PAGINA]
    compradoras.sort(key=lambda c: orgaos.ordem_alfabetica(c["nome"], c["uasg"]))
    todas = len(qualidade["por_unidade_compradora"])
    quais = (f'As {inteiro(len(compradoras))} com mais registros, entre as {inteiro(todas)} que têm {MINIMO_DE_REGISTROS} ou mais; o arquivo '
             "traz todas" if todas > len(compradoras) else f"Unidades com {MINIMO_DE_REGISTROS} registros ou mais")
    das_compradoras = _recorte("Unidade compradora", [(_comprador(c["uasg"], c["nome"]), c) for c in compradoras],
                               quais) if compradoras else f"<p>Nenhuma tem {MINIMO_DE_REGISTROS} registros ou mais nesta carga.</p>"
    corpo = f'''<h1>Qualidade dos dados publicados</h1>
<p class="guia">{O_QUE_MEDE}</p>
<p>Os números valem para {plural(total, "registro desta carga", "registros desta carga")}, que ainda é parcial. Não há nota nem ordem de
melhor para pior: as listas seguem o alfabeto ou o código. Com menos de {MINIMO_DE_REGISTROS} registros, a tabela mostra a contagem no
lugar do percentual. As definições estão na <a href="metodologia.html#qualidade">metodologia</a>, e os números, em
<a href="dados/qualidade.json" download>JSON</a>.</p>

<h2>Dá para comparar o preço?</h2>
<div class="par"><div><h3>Critério de julgamento</h3>
<p>Só o critério confirmado como preço unitário entra nas estatísticas do site. Compra por maior desconto não é falha de publicação: é
outra forma de julgar, em que o preço informado pode não ser o unitário.</p>
{do_criterio}</div>
<div><h3>Unidade de fornecimento</h3>
<p>É utilizável a unidade informada e sem a marca de <a href="metodologia.html#unidade-a-conferir">unidade a conferir</a>. A marca
precisa de {MINIMO_PARA_REGRA} preços comparáveis no grupo: ela não foi calculada em {inteiro(unidade["utilizavel_nao_avaliada"]["registros"])}
dos registros utilizáveis.</p>
{da_unidade}</div></div>

<h2>O que vem preenchido</h2>
<div class="par"><div>{dos_campos}</div>
<div><p>A capacidade só conta na embalagem que vem com uma medida, como o pacote em gramas. Aí, zero é falta. Na venda por quilo ou por
unidade, zero é o normal.</p>
<p>A marca omitida por este site para não identificar o fornecedor conta como preenchida, porque a fonte a publicou. Foram
{plural(campos["marca"]["omitidas"], "marca", "marcas")}. Preenchido não quer dizer informativo: um texto como “não se aplica” ou
“conforme edital” também conta.</p></div></div>

<h2 id="idade">Idade dos registros</h2>
{_idade_dos_registros(geral["idade"])}
<p>Isso não é atraso de publicação. A fonte informa a data da compra, mas não quando o registro foi publicado, então o atraso não pode ser
medido aqui.</p>

<h2>Por esfera</h2>
<p>Nestas tabelas, um percentual baixo pode vir do tipo de compra ou do material. Ele não diz nada sobre como o órgão compra.</p>
{_recorte("Esfera", [(e(m["nome"] or m["esfera"] or "Não informada"), m) for m in qualidade["por_esfera"]], "Esfera do órgão que comprou")}
<h2>Por estado</h2>
{_recorte("UF", [(e(m["uf"] or "Não informada"), m) for m in qualidade["por_uf"]], "Estado do órgão que comprou")}
<h2>Por classe de material</h2>
{_recorte("Classe", [(f'{int(m["classe"])}, {e(m["nome"] or "sem nome")}', m) for m in qualidade["por_classe"]], "Classe do catálogo do governo federal")}
<h2>Por unidade compradora</h2>
{das_compradoras}'''
    descricao = ("O que o Compras.gov.br publica, e o que deixa em branco, nas compras de materiais: preço confirmado, unidade, embalagem, data, "
                 "município e marca, por esfera, UF, classe e unidade compradora.")
    return pagina(f"Qualidade dos dados publicados | {NOME}", corpo, atual="qualidade.html",
                  procedencia=procedencia_do(qualidade, qualidade["coleta_fim"]),
                  descricao=descricao)


# ---------- órgãos ----------

def _anos(periodo: list[str] | None) -> str:
    if not periodo:
        return ""
    primeiro, ultimo = periodo[0][:4], periodo[1][:4]
    return primeiro if primeiro == ultimo else f"{primeiro} a {ultimo}"


def _contagem(partes) -> str:
    return "<small>" + e(", ".join(parte for parte in partes if parte)) + "</small>"


def _razao(comparacao: dict) -> str:
    if comparacao["razao"] is None:
        return f'não calculada<br>{selo(comparacao["aviso"], "orgaos")}'
    texto = f'{comparacao["razao"]:.2f}'.replace(".", ",") if comparacao["razao"] >= 0.005 else "menos de 0,01"
    return texto + (f'<br>{selo(comparacao["aviso"], "orgaos")}' if comparacao["aviso"] else "")


def _material_na_unidade(item: dict, destinos: Mapping[tuple[str, int, str], str] | None = None) -> str:
    """O material com o link para o grupo de código e unidade na página dele."""
    chave = (str(item["pdm"]), int(item["codigo"]), item["unidade"])
    padrao = f'../material/{item["pdm"]}.html#{ancora(item["codigo"], item["unidade"])}'
    destino = destinos.get(chave, padrao) if destinos is not None else padrao
    return f'<a href="{e(destino)}">{e(nome_do_material(item["pdm"], item["material"]))}</a>' + _contagem([str(int(item["codigo"])), item["unidade"]])


def _motivos_da_linha(comparacao: dict) -> str:
    fora = comparacao["fora_da_comparacao"]
    motivos = (("sem_preco_unitario", "sem preço unitário confirmado"), ("unidade_em_duvida", "com dúvida na unidade"),
               ("sem_correcao", "sem correção pelo IPCA"))
    return _contagem([f'{plural(n, "registro", "registros")} {texto}' for chave, texto in motivos if (n := fora.get(chave))])


def _linha_da_comparacao(comparacao: dict, esfera: str | None,
                         destinos: Mapping[tuple[str, int, str], str] | None = None) -> list[str]:
    material = _material_na_unidade(comparacao, destinos)
    pares, registros = comparacao["pares"], inteiro(comparacao["registros"])
    if not pares:
        so_falta_o_indice = comparacao["fora_da_comparacao"].get("sem_correcao")
        return [material, registros, "sem correção pelo IPCA" if so_falta_o_indice else "sem preço comparável", "", "", "", _motivos_da_linha(comparacao)]
    atipicos, da_epoca = comparacao["valores_atipicos"], comparacao.get("mediana_da_epoca")
    do_orgao = (e(preco(comparacao["mediana"])) + (_contagem([f"{preco(da_epoca)} na época"]) if da_epoca is not None else "")
                + _contagem([plural(comparacao["precos"], "preço", "preços"), _datas_dos_precos(comparacao["periodo"])])
                + (f'<br>{selo(plural(atipicos, "valor atípico", "valores atípicos"), "valor-atipico", "atipico")}' if atipicos else ""))
    periodo = _datas_dos_precos(pares["periodo"]) if pares["mediana"] is not None else ""
    quem = _contagem([plural(pares["orgaos"], "órgão", "órgãos"), plural(pares["precos"], "preço", "preços"), periodo]
                     if pares["orgaos"] else ["nenhum outro órgão da esfera"])
    if pares["mediana"] is None:
        if not esfera:
            quem = _contagem(["esfera do órgão não informada"])
        else:
            minimos = []
            if pares["orgaos"] < orgaos.MINIMO_DE_PARES:
                minimos.append(f"{orgaos.MINIMO_DE_PARES} órgãos")
            if pares["precos"] < orgaos.MINIMO_DE_PRECOS_DOS_PARES:
                minimos.append(f"{orgaos.MINIMO_DE_PRECOS_DOS_PARES} preços")
            quem += _contagem(["exige ao menos " + " e ".join(minimos)])
        return [material, registros, do_orgao, "", "", "", e(pares["grupo"]) + quem]
    return [material, registros, do_orgao, e(preco(pares["mediana"])), f'{e(preco(pares["q1"]))} a {e(preco(pares["q3"]))}',
            _razao(comparacao), e(pares["grupo"]) + quem]


def _fora_da_comparacao(comparacoes: list[dict]) -> str:
    """Quantos registros ficaram fora da comparação, e por quê."""
    motivos = (("sem_preco_unitario", "sem preço unitário confirmado"), ("unidade_em_duvida", "com dúvida na unidade"),
               ("sem_correcao", "sem correção pelo IPCA, por ser de mês posterior ao último divulgado ou não ter data"))
    partes = [f'{plural(quantos, "registro", "registros")} {texto}' for motivo, texto in motivos
              if (quantos := sum(comparacao["fora_da_comparacao"].get(motivo, 0) for comparacao in comparacoes))]
    lista = " e ".join([", ".join(partes[:-1]), partes[-1]] if len(partes) > 1 else partes)
    return f'<p class="nota">Fora da comparação: {lista}. Eles continuam nas páginas dos materiais.</p>' if partes else ""


def _valores_da_comparacao(valores: dict, raiz: str) -> str:
    """Se os dois lados estão corrigidos, e para que mês."""
    if not valores["corrigidos_pelo_ipca"]:
        return "Os valores são da época de cada compra, sem correção pela inflação."
    return (f'Os preços dos dois lados estão <a href="{raiz}metodologia.html#ipca">corrigidos pelo IPCA</a> para '
            f'<strong>{mes_e_ano(valores["referencia"])}</strong>, e a mediana do órgão na época vai logo abaixo da corrigida.')


def _fornecedores_do_orgao(fornecedores: dict, total: int) -> str:
    linhas = [[_pelo_cnpj(f["documento"]), inteiro(f["registros"]), parcela(f["registros"] / total)]
              for f in fornecedores["com_nome"]]
    if demais := fornecedores["demais_com_nome"]:
        linhas.append([f'outras pessoas jurídicas ({inteiro(demais["fornecedores"])})', inteiro(demais["registros"]),
                       parcela(demais["registros"] / total)])
    linhas += [[e(f["classe"]), inteiro(f["registros"]), parcela(f["registros"] / total)] for f in fornecedores["sem_nome"]]
    nota = O_NOME_ESTA_NA_PAGINA_DELE if fornecedores["com_nome"] else ""
    if fornecedores["sem_nome"]:
        nota += ('<p class="nota">Quem não é identificado aparece pela classe, com o número de registros. O de fornecedores diferentes não é '
                 'informado. <a href="../metodologia.html#fornecedores">Por que alguns não têm CNPJ</a>.</p>')
    return nota + tabela(["Fornecedor", "Registros", "Parcela dos registros"], linhas, "Registros por fornecedor", (1, 2))


def _qualidade_do_orgao(medida: dict) -> str:
    total, campos = medida["registros"], medida["campos"]
    itens = [("Critério confirmado", de_um_total(medida["criterio"]["preco_unitario"]["registros"], total)),
             ("Unidade utilizável", de_um_total(medida["unidade"]["utilizavel"]["registros"], total)),
             ("Capacidade da embalagem", de_um_total(campos["capacidade"]["registros"], campos["capacidade"]["de"])),
             ("Data", de_um_total(campos["data"]["registros"], total)), ("Município", de_um_total(campos["municipio"]["registros"], total)),
             ("Marca", de_um_total(campos["marca"]["registros"], total))]
    return ('<dl class="numeros">' + "".join(f"<div><dt>{nome}</dt><dd>{e(valor)}</dd></div>" for nome, valor in itens) + "</dl>"
            + _idade_dos_registros(medida["idade"]))


def pagina_do_orgao(orgao: dict, destinos: Mapping[tuple[str, int, str], str] | None = None) -> str:
    uasg, total = orgao["uasg"], orgao["registros"]
    nome = nome_da_unidade_compradora(uasg, orgao["nome"])
    onde = " / ".join(parte for parte in (orgao["municipio"], orgao["uf"]) if parte)
    esfera = ESFERAS.get(orgao["esfera"])
    comparacoes = sorted(orgao["comparacoes"], key=lambda c: -c["registros"])[:COMPARACOES_NA_PAGINA]
    mostradas = {(c["codigo"], c["unidade"]) for c in comparacoes}
    comparacoes = [c for c in orgao["comparacoes"] if (c["codigo"], c["unidade"]) in mostradas]  # de volta à ordem alfabética
    legenda = ("Preço por código e unidade de fornecimento, em ordem alfabética do material" if len(comparacoes) == len(orgao["comparacoes"]) else
               f'Os {inteiro(len(comparacoes))} com mais registros, de {inteiro(len(orgao["comparacoes"]))}; o arquivo traz todos')
    com_pares = sum(1 for c in orgao["comparacoes"] if c["pares"] and c["pares"]["mediana"] is not None)
    recentes = [(compra, _partes_da_compra(compra)) for compra in orgao["compras_recentes"]]
    compras = [[partes["quando"], f'<a href="../material/{e(compra["pdm"])}.html">{e(nome_do_material(compra["pdm"], compra["material"]))}</a>'
                + _contagem([str(int(compra["codigo"])), compra["unidade"]]), partes["preco"], partes["quantidade"], partes["fornecedor"],
                partes["marca"]] for compra, partes in recentes]
    corpo = f'''<h1>{e(nome)}</h1>
<p class="guia">O que esta unidade comprou, nos registros desta carga, que ainda é parcial, e a mediana dos preços dela ao lado da de
órgãos parecidos.</p>
<p>{orgaos.O_QUE_COMPARA}</p>
<p class="procedencia">Unidade compradora (UASG) {e(uasg)}{f", esfera {e(esfera.lower())}" if esfera else ", esfera não informada"}{f", {e(onde)}" if onde else ""}.
{plural(total, "registro", "registros")} de {plural(orgao["materiais"], "material", "materiais")}, em
{plural(orgao["compras"], "compra", "compras")}.</p>
<p>Baixar: <a href="../dados/orgao/{e(uasg)}.json" download>resumo em JSON</a>. Todos os registros estão no Parquet de cada classe, em
<a href="../dados.html">Baixar dados</a>.</p>

<h2>Preços e órgãos parecidos</h2>
<p>Comparamos apenas preços do mesmo código de material e da mesma unidade de fornecimento.
Uma diferença de preço, por si só, não explica a causa.</p>
<p>Órgãos parecidos são as outras unidades compradoras da mesma esfera e da mesma UF. Se não houver {orgaos.MINIMO_DE_PARES} delas com
{orgaos.MINIMO_DE_PRECOS_DOS_PARES} preços, valem as da mesma esfera no Brasil. A última coluna diz qual grupo foi usado. A razão é a mediana
do órgão dividida pela dos pares: 1,00 quer dizer medianas iguais. {_valores_da_comparacao(orgao["valores"], "../")}
<a href="../metodologia.html#orgaos">Como a comparação é feita</a>.</p>
<p>{inteiro(com_pares)} de {plural(len(orgao["comparacoes"]), "combinação de código e unidade tem", "combinações de código e unidade têm")} pares
suficientes.</p>
{_fora_da_comparacao(orgao["comparacoes"])}
{tabela(["Material", "Registros", "Mediana do órgão", "Mediana dos pares", "Metade dos pares fica entre", "Razão", "Grupo de pares"],
        [_linha_da_comparacao(c, orgao["esfera"], destinos) for c in comparacoes], legenda, (1, 2, 3, 4, 5), "medidas")}

<h2>De quem comprou</h2>
{_fornecedores_do_orgao(orgao["fornecedores"], total)}

<h2>Qualidade dos dados publicados</h2>
<p>É o que a fonte publica sobre as compras desta unidade, nunca a conduta dela.
<a href="../metodologia.html#qualidade">O que cada número quer dizer</a>.</p>
{_qualidade_do_orgao(orgao["qualidade"])}

<h2>Compras recentes</h2>
{tabela(["Compra", "Material", "Preço unitário", "Quantidade", "Fornecedor", "Marca"], compras,
        f'As {len(compras)} mais recentes de {inteiro(total)}; a data abre o registro original', (2, 3), "larga", (1, 4, 5))}'''
    descricao = (f'{nome}{f" ({onde})" if onde else ""}: {plural(total, "registro de preço", "registros de preço")} de '
                 f'{plural(orgao["materiais"], "material", "materiais")}, com a mediana do que pagou ao lado da de órgãos parecidos e o link das compras '
                 "recentes.")
    return pagina(f"{nome}: compras e preços | {NOME}", corpo, raiz="../", procedencia=procedencia_do(orgao, orgao["coleta_fim"]),
                  descricao=descricao)


def pagina_dos_orgaos(indice: dict) -> str:
    com_pagina = indice["orgaos"]
    linhas = [[_comprador(o["uasg"], o["nome"]), e(ESFERAS.get(o["esfera"], "não informada")), e(o["uf"] or "não informada"),
               e(o["municipio"] or "não informado"), inteiro(o["registros"]), inteiro(o["materiais"])] for o in com_pagina]
    fora = indice["com_registros_e_codigo_fora_do_formato"]
    sem_codigo = f' {plural(fora, "outra tem", "outras têm")} registros suficientes, mas o código não está no formato da fonte.' if fora else ""
    lista = tabela(["Unidade compradora", "Esfera", "UF", "Município", "Registros", "Materiais"], linhas,
                   "Unidades compradoras com página, em ordem alfabética", (4, 5)) if linhas else "<p>Nenhuma unidade tem página nesta carga.</p>"
    corpo = f'''<h1>Órgãos</h1>
<p class="guia">O que cada unidade compradora pagou, ao lado de órgãos parecidos. Unidade compradora é a repartição que fez a compra; um
órgão pode ter várias.</p>
<p>{orgaos.O_QUE_COMPARA}</p>
<p>Esta carga, que ainda é parcial, tem {plural(indice["unidades_compradoras"], "unidade compradora", "unidades compradoras")}.
{plural(len(com_pagina), "tem", "têm")} página, porque {"soma" if len(com_pagina) == 1 else "somam"} {MINIMO_DE_REGISTROS} registros ou
mais.{sem_codigo} A lista segue o alfabeto, nunca o preço nem a qualidade dos dados.
<a href="metodologia.html#orgaos">Como a comparação é feita</a>.</p>
<div class="busca" role="search" id="caixa-de-busca" hidden>
<label for="busca">Filtrar por nome, código, UF ou município</label>
<input type="search" id="busca" autocomplete="off" spellcheck="false" maxlength="100" aria-describedby="situacao">
<p id="situacao" role="status"></p>
</div>
{lista}'''
    descricao = (f'O que {plural(len(com_pagina), "unidade compradora", "unidades compradoras")} do poder público pagou por materiais, ao lado de órgãos '
                 "parecidos. Busca por nome, código, UF ou município.")
    return pagina(f"Órgãos | {NOME}", corpo, atual="orgaos.html", scripts=("orgaos.js",),
                  procedencia=procedencia_do(indice, indice["coleta_fim"]), descricao=descricao)


# ---------- fornecedores ----------

def _mediana_e_quantos(medidas: dict, referencia: str | None, extra: str = "") -> str:
    """A mediana da época, quantos preços entram nela e de quando são. Com a série, a corrigida em letra menor, que diz se usa menos preços."""
    texto = e(preco(medidas["mediana"])) + _contagem([plural(medidas["precos"], "preço", "preços"), _anos(medidas["periodo"]), extra])
    if referencia:
        corrigida, fora = medidas["mediana_corrigida"], medidas["sem_correcao"]
        quantos = f', de {inteiro(medidas["precos"] - fora)} dos {inteiro(medidas["precos"])} preços' if fora else ""
        texto += _contagem([f"{preco(corrigida)} corrigida{quantos}" if corrigida is not None else "sem correção pelo IPCA"])
    return texto


def _esfera(codigo: str | None) -> str:
    """Um código que o site não conhece aparece como veio, para não se misturar com o que a fonte não informou."""
    return e(ESFERAS.get(codigo, codigo or "não informada"))


def _linha_do_item(item: dict, referencia: str | None,
                   destinos: Mapping[tuple[str, int, str], str] | None = None) -> list[str]:
    dele, de_todos = item["do_fornecedor"], item["de_todos"]
    if not dele:
        return [_material_na_unidade(item, destinos), inteiro(item["registros"]), "<small>sem preço comparável</small>", ""]
    atipicos, a_conferir, selos = item["valores_atipicos"], item["unidades_a_conferir"], []
    if atipicos:
        selos.append(selo(plural(atipicos, "valor atípico", "valores atípicos"), "valor-atipico", "atipico"))
    if a_conferir:
        selos.append(selo(plural(a_conferir, "unidade a conferir", "unidades a conferir"), "unidade-a-conferir"))
    if de_todos:
        geral = _mediana_e_quantos(de_todos, referencia, "todos deste fornecedor" if de_todos["precos"] == dele["precos"] else "") \
            + _selo_da_dispersao(de_todos)
    else:
        geral = "<small>não comparada: a unidade não está completa</small>"
    return [_material_na_unidade(item, destinos), inteiro(item["registros"]),
            _mediana_e_quantos(dele, referencia) + " ".join(selos), geral]


def _os_com_mais_registros(lista: list[dict], quantos: int) -> list[dict]:
    """Corta a lista longa sem mudar a ordem: ficam os que têm mais registros, ainda em ordem alfabética."""
    escolhidos = sorted(range(len(lista)), key=lambda posicao: (-lista[posicao]["registros"], posicao))[:quantos]
    return [lista[posicao] for posicao in sorted(escolhidos)]


def _legenda_da_lista(mostrados: list, todos: list, inteira: str) -> str:
    return inteira if len(mostrados) == len(todos) else \
        f"{inteiro(len(mostrados))} com mais registros, de {inteiro(len(todos))}, em ordem alfabética; o arquivo traz todos"


def pagina_do_fornecedor(fornecedor: dict, destinos: Mapping[tuple[str, int, str], str] | None = None) -> str:
    nome, total, referencia = fornecedor["nome"], fornecedor["registros"], fornecedor["valores"]["referencia"]
    numeros = [("Registros", inteiro(total)), ("Preços usados nas contas", inteiro(fornecedor["precos"])),
               ("Materiais", inteiro(fornecedor["materiais"])), ("Unidades compradoras", inteiro(fornecedor["orgaos"])),
               ("Estados", inteiro(fornecedor["ufs"]))]
    itens = _os_com_mais_registros(fornecedor["itens"], ITENS_NA_PAGINA)
    compradores = _os_com_mais_registros(fornecedor["compradores"], COMPRADORES_NA_PAGINA)
    linhas_dos_compradores = [[_comprador(c["uasg"], c["nome"], "../", c["pagina"]), _esfera(c["esfera"]),
                               e(c["uf"] or "não informada"), inteiro(c["registros"])] for c in compradores]
    sem_codigo = fornecedor["registros_sem_comprador"]
    compras = []
    for compra in fornecedor["compras_recentes"]:
        partes = _partes_da_compra(compra)
        material = (f'<a href="../material/{e(compra["pdm"])}.html">{e(nome_do_material(compra["pdm"], compra["material"]))}</a>'
                    + _contagem([str(int(compra["codigo"])), compra["unidade"]]))
        compras.append([partes["quando"], material, partes["preco"], partes["quantidade"], _quem_comprou(compra), partes["marca"]])
    if referencia:
        valores = (f'As medianas são da época de cada compra. Em letra menor, a dos preços <a href="../metodologia.html#ipca">corrigidos pelo '
                   f"IPCA</a> para {mes_e_ano(referencia)}.")
    else:
        valores = "As medianas são da época de cada compra, sem correção pela inflação."
    ressalva = f'<p class="nota">Nome: {e(fornecedor["ressalva"])}.</p>' if fornecedor["ressalva"] else ""
    corpo = f'''<h1>{e(nome)}</h1>
<p class="guia">O que foi comprado deste fornecedor, e por quem, nos registros desta carga, que ainda é parcial.</p>
<p>{perfil.O_QUE_MOSTRA}</p>
<p class="procedencia">CNPJ {e(fornecedor["cnpj_formatado"])}. Cada filial tem o próprio CNPJ e a própria página.</p>
{ressalva}<dl class="numeros">{"".join(f"<div><dt>{rotulo}</dt><dd>{valor}</dd></div>" for rotulo, valor in numeros)}</dl>
{_fora_das_estatisticas(fornecedor["fora_das_estatisticas"])}
<p>Baixar: <a href="../dados/fornecedor/{e(fornecedor["cnpj"])}.json" download>resumo em JSON</a>. Todos os registros estão no Parquet de
cada classe, em <a href="../dados.html">Baixar dados</a>.</p>

<h2>O que forneceu</h2>
<p>A mediana de todos é a da página do material: o mesmo código e a mesma unidade, com os preços de todos os fornecedores, incluídos os
deste. {valores} <a href="../metodologia.html#paginas-de-fornecedor">O que a tabela diz e o que não diz</a>.</p>
{tabela(["Material", "Registros", "Mediana deste fornecedor", "Mediana de todos"], [_linha_do_item(item, referencia, destinos) for item in itens],
        _legenda_da_lista(itens, fornecedor["itens"], "Por código e unidade, em ordem alfabética do material"), (1, 2, 3), "compacta")}

<h2>Quem comprou</h2>
{tabela(["Unidade compradora", "Esfera", "UF", "Registros"], linhas_dos_compradores,
        _legenda_da_lista(compradores, fornecedor["compradores"], "Unidades compradoras, em ordem alfabética"), (3,),
        "compacta") if compradores else ""}
{f'<p class="nota">{plural(sem_codigo, "registro não informa", "registros não informam")} a unidade compradora.</p>' if sem_codigo else ""}
<div class="par"><div>{tabela(["UF", "Registros"], [[e(uf["uf"] or "não informada"), inteiro(uf["registros"])] for uf in fornecedor["por_uf"]],
                              "Estado do órgão que comprou", (1,))}</div>
<div>{tabela(["Esfera", "Registros"], [[_esfera(esfera["esfera"]), inteiro(esfera["registros"])]
                                       for esfera in fornecedor["por_esfera"]], "Esfera do órgão que comprou", (1,))}</div></div>

<h2>Compras recentes</h2>
{tabela(["Compra", "Material", "Preço unitário", "Quantidade", "Quem comprou", "Marca"], compras,
        f"As {len(compras)} mais recentes de {inteiro(total)}; a data abre o registro original" if total > len(compras) else
        "Todos os registros; a data abre o registro original", (2, 3), "larga", (1, 4, 5))}'''
    # A razão social de uma limitada pode ter o sobrenome dos sócios: a página existe para quem está no site, não para quem busca o nome.
    return pagina(f"{nome}: o que forneceu | {NOME}", corpo, raiz="../", procedencia=procedencia_do(fornecedor, fornecedor["coleta_fim"]),
                  nos_buscadores=False)


def _quem_nao_esta_na_lista(indice: dict) -> str:
    """Quantos registros têm fornecedor com nome e quantos não, por classe. É o que separa a lista do conjunto de todos os fornecedores."""
    total, com_nome, sem_nome = indice["registros"], indice["registros_com_nome"], indice["sem_nome"]
    contados = all(classe["fornecedores"] is not None for classe in sem_nome)

    def registros(quantos: int) -> str:
        return f"{inteiro(quantos)}<small>{parcela(quantos / total)}</small>"

    linhas = [["pessoa jurídica, com nome nesta lista", registros(com_nome), inteiro(len(indice["fornecedores"]))],
              *([e(classe["classe"]), registros(classe["registros"]), inteiro(classe["fornecedores"]) if contados else "não se sabe"]
                for classe in sem_nome)] if total else []
    nota = "" if contados else (
        '<p class="nota">Parte dos registros foi mantida de uma publicação anterior, que não guarda o identificador de quem está sem nome. Por '
        "isso não dá para dizer quantos fornecedores diferentes são.</p>")
    return (tabela(["Classe do fornecedor", "Registros", "Fornecedores diferentes"], linhas,
                   "Registros desta carga, pela classe do fornecedor", (1, 2), "compacta")
            + nota) if linhas else ""


def pagina_dos_fornecedores(indice: dict) -> str:
    fornecedores, total = indice["fornecedores"], indice["registros"]
    if fornecedores:
        resumo = (f'Esta carga, que ainda é parcial, tem {plural(total, "registro", "registros")}. Em '
                  f'{inteiro(indice["registros_com_nome"])}, o fornecedor aparece com nome: '
                  f'{plural(len(fornecedores), "CNPJ, listado", "CNPJs, listados")} abaixo. Nos outros {inteiro(indice["registros_sem_nome"])}, não.')
    elif not (indice["cadastro_do_cnpj"] or indice.get("cadastros_do_cnpj")):
        resumo = (f'Esta carga tem {plural(total, "registro", "registros")} e foi gerada sem o cadastro do CNPJ. Sem ele, nenhum fornecedor pode ser '
                  "confirmado como pessoa jurídica, e por isso nenhum aparece com nome nem tem página.")
    else:
        resumo = f'Esta carga tem {plural(total, "registro", "registros")}, e nenhum fornecedor dela pode aparecer com nome.'
    linhas = [[_fornecedor(f["nome"], f["cnpj"]), inteiro(f["registros"]), inteiro(f["materiais"]), inteiro(f["orgaos"]), inteiro(f["ufs"]),
               _anos(f["periodo"]) or "sem data"] for f in fornecedores]
    lista = f'''<h2>Fornecedores com nome</h2>
<p>{perfil.O_QUE_MOSTRA} A lista segue o alfabeto, nunca o número de registros nem o preço.</p>
<div class="busca" role="search" id="caixa-de-busca" hidden>
<label for="busca">Filtrar por razão social ou CNPJ</label>
<input type="search" id="busca" autocomplete="off" spellcheck="false" maxlength="100" aria-describedby="situacao">
<p id="situacao" role="status"></p>
</div>
<div id="lista-de-fornecedores">{tabela(["Fornecedor", "Registros", "Materiais", "Unidades compradoras", "Estados", "Compras de"], linhas,
                                        "Pessoas jurídicas com nome, em ordem alfabética", (1, 2, 3, 4, 5), "compacta")}</div>''' if linhas else ""
    corpo = f'''<h1>Fornecedores</h1>
<p class="guia">O que foi comprado de cada pessoa jurídica que aparece com nome, e por quem.</p>
<p>{perfil.QUEM_ENTRA} <a href="metodologia.html#fornecedores">Quem fica sem nome, e por quê</a>.</p>
<p>{resumo}</p>
{_quem_nao_esta_na_lista(indice)}
{lista}'''
    # A lista traz as mesmas razões sociais e CNPJs das páginas individuais: fica fora dos buscadores como elas.
    return pagina(f"Fornecedores | {NOME}", corpo, atual="fornecedores.html", scripts=("fornecedores.js",) if linhas else (),
                  procedencia=procedencia_do(indice, indice["coleta_fim"]), nos_buscadores=False)


# ---------- metodologia ----------

_CANAL_PUBLICO = re.compile(r"^https://github\.com/[^/]+/[^/]+/issues(?:/|\?|$)", re.IGNORECASE)


def _link_canal(url: str) -> str:
    return f'<a href="{e(url)}" rel="noopener noreferrer">{e(url.removeprefix("https://"))}</a>'


def _link_formulario(url: str) -> str:
    """Só o domínio: o endereço de um formulário é um código comprido, que não diz nada a quem lê."""
    dominio = url.removeprefix("https://").split("/")[0]
    return f'<a href="{e(url)}" rel="noopener noreferrer">este formulário, em {e(dominio)}</a>'


def _canal(canal: str | None, canal_retirada: str | None = None) -> str:
    if canal and canal_retirada:
        return (f"<p>Para reportar erro nos dados ou no código, use {_link_canal(canal)}.</p>"
                f"<p>Para pedir a retirada de um dado seu em canal privado, use {_link_formulario(canal_retirada)}.</p>")
    if canal:
        if _CANAL_PUBLICO.match(canal):
            return (f"<p>Para reportar erro nos dados ou no código, use {_link_canal(canal)}.</p>"
                    '<p class="aviso">Esta é uma versão de trabalho, ainda não publicada. O formulário privado para pedido de '
                    "retirada de dado entra aqui antes da publicação.</p>")
        return f"<p>Escreva em {_link_canal(canal)}.</p>"
    if canal_retirada:
        return (f"<p>Para pedir a retirada de um dado seu em canal privado, use {_link_formulario(canal_retirada)}.</p>"
                '<p class="aviso">Esta é uma versão de trabalho, ainda não publicada. O endereço para reportar erros entra aqui '
                "antes da publicação.</p>")
    return ('<p class="aviso">Esta é uma versão de trabalho, ainda não publicada. O endereço para os avisos entra aqui antes da '
            "publicação.</p>")


def _secao_do_ipca(ipca: dict) -> str:
    referencia, fora = mes_e_ano(ipca["referencia"]), sem_correcao(ipca["sem_correcao"])
    return f'''<h2 id="ipca">Correção pelo IPCA</h2>
<p>O IPCA é o índice oficial de inflação do Brasil. A correção usa o número-índice mensal do IBGE (tabela {inflacao.AGREGADO}, variável
{inflacao.VARIAVEL}, base {inflacao.BASE}), baixado em {data(ipca["coletado_em"])}. A série usada está em <a href="dados/ipca.json">JSON</a>.</p>
<p>Preço corrigido = preço da compra × (índice de {referencia} ÷ índice do mês da compra). O resultado diz quanto aquele valor representa em
dinheiro de {referencia}, o último mês da série.</p>
<ul>
<li><strong>O preço da compra não muda.</strong> Ele continua ao lado do corrigido, na lista de compras, no CSV e no Parquet, e é o que está no
registro original. A conferência também é feita só com ele.</li>
<li><strong>Compra recente pode ficar sem correção.</strong> O IBGE divulga o índice de um mês no começo do mês seguinte. Até lá, a compra tem só o
valor da época, e nenhuma inflação é estimada. A compra sem data também não tem correção, nem o registro que fica fora das estatísticas,
porque o campo dele pode não ser um preço unitário ou a embalagem não diz quanto cabe nela. Nesta carga,
{f"{inteiro(ipca['precos_corrigidos'])} preços foram corrigidos e {inteiro(sum(ipca['sem_correcao'].values()))} não: {fora}" if fora else f"os {inteiro(ipca['precos_corrigidos'])} preços usados nas contas foram corrigidos"}.</li>
<li><strong>Valor atípico e unidade a conferir</strong> continuam calculados com o valor da época.</li>
<li><strong>Nos gráficos por mês</strong>, a linha azul e a área clara são corrigidas, e a linha cinza é a mediana da época.</li>
</ul>
<p>O IPCA mede o custo de vida das famílias, não o preço de cada material. Um produto pode ter subido mais ou menos que ele, e é isso que a
linha corrigida mostra.</p>

'''


def _secao_da_anp(anp: dict) -> str:
    codigos = [f"{PRODUTOS_DA_ANP[produto]} ({codigo})" for codigo, produto in varejo.PRODUTO_DO_CODIGO.items()]
    return f'''<h2 id="anp">Referência de varejo da ANP</h2>
<p>A Agência Nacional do Petróleo pesquisa toda semana o preço de bomba em postos de todo o país. Nas páginas de combustível, a compra aparece ao
lado da mediana desses preços no mesmo mês e na mesma UF. A série usada vai de {mes_e_ano(anp["mes_min"])} a
{mes_e_ano(anp["mes_max"])}, foi baixada em {data(anp["coletado_em"])} da
<a href="{e(varejo.PAGINA_DA_ANP)}" rel="noopener noreferrer">página de dados abertos da ANP</a> e está em <a href="dados/anp.json">JSON</a>.
Nesta carga, {plural(anp["precos_comparados"], "preço foi comparado", "preços foram comparados")} e
{plural(anp["precos_sem_referencia"], "ficou", "ficaram")} sem referência.</p>
<ul>
<li><strong>É preço de varejo.</strong> Mede o que o consumidor paga na bomba. Não é teto, nem preço de atacado, nem de licitação. Uma
compra pública pode incluir entrega, prazo, volume e taxa de cartão que o posto não cobra do consumidor. A razão diz a distância entre os
dois preços, não o motivo dela.</li>
<li><strong>Onde aparece:</strong> só nos códigos do catálogo cuja descrição é a do produto pesquisado: {", ".join(codigos[:-1])} e {codigos[-1]}.
Os outros combustíveis têm descrição ambígua ou não são pesquisados.</li>
<li><strong>Mesma unidade:</strong> litro para gasolina e diesel, e 13 kg para o gás. O botijão de 45 kg e o registro sem capacidade ficam
sem referência.</li>
<li><strong>Mediana e quartis das coletas:</strong> cada coleta semanal de um posto pesa igual. A média que a ANP publica é ponderada, e
por isso os números não são os mesmos.</li>
<li><strong>Cinco postos ou mais:</strong> mês e UF com menos de {varejo.MINIMO_DE_POSTOS} postos diferentes não viram referência. O mesmo
posto é visitado mais de uma vez por mês, e a tabela mostra as duas contas.</li>
<li><strong>Valores da época:</strong> os dois preços são do mês da compra. A comparação não usa a correção pela inflação.</li>
<li><strong>Quais compras entram:</strong> as que as estatísticas usam, com preço unitário confirmado. A razão só é calculada com
{varejo.MINIMO_DE_COMPARACOES} ou mais.</li>
<li><strong>Medicamentos não têm referência.</strong> A lista de preços máximos da CMED vale por apresentação, e o Compras.gov.br não
informa o EAN, o registro nem o código GGREM do que foi comprado. Só o nome não diz qual é o limite.</li>
</ul>

'''


FICHAS_DE_LICENCA = {
    "compras": "https://dados.gov.br/dados/conjuntos-dados/compras-publicas-do-governo-federal",
    "cnpj": "https://dados.gov.br/dados/conjuntos-dados/cadastro-nacional-da-pessoa-juridica---cnpj",
    "ipca": "https://dados.gov.br/dados/organizacoes/visualizar/instituto-brasileiro-de-geografia-e-estatistica-ibge",
    "anp": "https://dados.gov.br/dados/conjuntos-dados/serie-historica-de-precos-de-combustiveis-e-de-glp",
}
DATA_CONFERENCIA_LICENCAS = "29/12/2026"


def _link_ficha(url: str) -> str:
    return f'<a href="{e(url)}" rel="noopener noreferrer">ficha oficial no dados.gov.br</a>'


def _secao_de_licencas(manifesto: dict) -> str:
    itens = [
        f"<li><strong>Compras.gov.br (MGI / SEGES):</strong> licença declarada como "
        f"<code>Creative Commons Attribution</code> ({_link_ficha(FICHAS_DE_LICENCA['compras'])}).</li>"
    ]
    if manifesto.get("cadastro_do_cnpj") or manifesto.get("cadastros_do_cnpj"):
        itens.append(
            f"<li><strong>Cadastro do CNPJ (Receita Federal):</strong> licença declarada como "
            f"<code>Creative Commons Attribution</code> ({_link_ficha(FICHAS_DE_LICENCA['cnpj'])}). "
            f"O cadastro bruto não é redistribuído; entra apenas para classificar e mascarar fornecedores.</li>"
        )
    if manifesto.get("ipca"):
        itens.append(
            f"<li><strong>IPCA (IBGE, tabela {inflacao.AGREGADO}, variável {inflacao.VARIAVEL}):</strong> licença declarada como "
            f'<code>Other (Public Domain)</code> no conjunto "Índice Nacional de Preços ao Consumidor Amplo - IPCA" '
            f'(<a href="{e(FICHAS_DE_LICENCA["ipca"])}" rel="noopener noreferrer">catálogo oficial do IBGE no dados.gov.br</a>). '
            f"A correção monetária é transformação calculada por este projeto sobre o número-índice oficial.</li>"
        )
    if manifesto.get("anp"):
        itens.append(
            f"<li><strong>Série Histórica de Preços de Combustíveis e de GLP (ANP):</strong> licença declarada como "
            f"<code>Creative Commons Attribution</code> ({_link_ficha(FICHAS_DE_LICENCA['anp'])}). "
            f"As medianas e os quartis por mês e UF são agregações calculadas por este projeto.</li>"
        )
    return (
        '<h2 id="licencas">Fontes e licenças</h2>\n'
        f"<p>As licenças abaixo foram conferidas em {e(DATA_CONFERENCIA_LICENCAS)} nas fichas oficiais do Portal Brasileiro de Dados Abertos "
        "(dados.gov.br), listando apenas as fontes usadas nesta geração:</p>\n"
        f"<ul>\n{chr(10).join(itens)}\n</ul>\n"
        "<p>O portal dados.gov.br declara <code>Creative Commons Attribution</code> sem explicitar a versão (3.0 ou 4.0). "
        "Os textos, as agregações e os mascaramentos deste site são processamentos próprios sobre essas fontes oficiais.</p>\n\n"
    )


def pagina_da_metodologia(manifesto: dict, conciliacao: dict, canal: str | None = None,
                          canal_retirada: str | None = None, responsavel: str | None = None) -> str:
    responsavel = responsavel_valido(responsavel)
    mantenedor = f"\n<p>Este site é mantido por {e(responsavel)}.</p>" if responsavel is not None else ""
    causas = "".join(f"<li>{e(causa)}{'.' if causa is CAUSAS[-1] else ';'}</li>" for causa in CAUSAS)
    multiplo = numero(float(precos.MULTIPLO))
    cadastro, mantidas = manifesto["cadastro_do_cnpj"], _mantidas(manifesto)
    edicao = f", na edição de {mes_e_ano(cadastro)}" if cadastro else ""
    if not cadastro and manifesto.get("cadastros_do_cnpj"):
        edicao = ', na edição usada em cada classe, que está em <a href="dados.html#classes">Baixar dados</a>'
    de_antes = (f'''<p>{plural(mantidas["classes"], "classe foi mantida", "classes foram mantidas")} de uma publicação anterior, porque não
{"entrou" if mantidas["classes"] == 1 else "entraram"} na última coleta. A data da coleta e o cadastro de cada classe estão em <a
href="dados.html#classes">Baixar dados</a>. Uma classe nunca mistura duas coletas. Quem tem nome numa classe mantida é conferido de novo
no cadastro usado a cada geração, e perde o nome se não puder mais aparecer. Quem estava sem nome continua assim até a classe ser
coletada de novo.</p>
''' if mantidas else "")
    ipca = manifesto.get("ipca")
    valores = (f'''O preço de cada compra é o da época. As páginas dos materiais e a comparação entre órgãos trazem também os valores
corrigidos <a href="#ipca">pelo IPCA</a> para {mes_e_ano(ipca["referencia"])}.''' if ipca else
               "Os valores são os da época da compra, sem correção pela inflação.")
    datas_diferentes = ("Os preços são de datas diferentes, e por isso são corrigidos pelo IPCA dos dois lados" if ipca else
                        "Os preços são de datas diferentes, sem correção\npela inflação")
    conferidos = (f''' Dos gravados, {inteiro(mantidas["registros"])} são de classes mantidas e foram comparados com o que a publicação
anterior declarou.''' if mantidas else "")
    corpo = f'''<h1>Metodologia</h1>
<p class="guia">De onde vêm os números, quais contas são feitas e o que fica de fora.</p>

<h2 id="fonte">Fonte e cobertura</h2>
<p>Os preços vêm do módulo de pesquisa de preços dos dados abertos do Compras.gov.br. {COBERTURA}</p>
<p>A carga atual é parcial. Ela tem {plural(manifesto["registros"], "registro", "registros")}, e a última coleta terminou em
{data(manifesto["coleta_fim"])}. As datas de coleta seguem o horário UTC. Cada página de material diz quantos registros a fonte
informa e quantos foram usados. Por isso, o número de registros de um material não diz quanto o governo comprou dele.</p>
{de_antes}<p>{valores}</p>

<h2 id="unidade">Código e unidade</h2>
<p>Um preço só é comparado com outros do mesmo código de catálogo e da mesma unidade de fornecimento. Quilo, pacote de 500 gramas
e caixa ficam em grupos separados, e nenhum valor é convertido de uma unidade para outra.</p>

<h2 id="criterio">Quais preços entram nas contas</h2>
<p>Só entram na mediana, nos quartis, nos gráficos e na lista de fornecedores os registros com critério de julgamento confirmado
como preço unitário e com preço acima de zero. Nas compras por maior desconto, o campo de preço pode trazer um valor que não é
unitário. Em outras, a fonte não confirma o critério. Esses registros continuam na lista de compras, com um selo, e no CSV.</p>
<p>Também fica fora o preço da embalagem que não diz quanto cabe nela, porque um saco de 1 kg e um de 50 kg cairiam na mesma mediana. São dois
casos: a unidade traz uma medida sem a capacidade, como “EMB KG”, ou a capacidade sem a medida, como “CX 50”. Nenhuma capacidade é
suposta. O registro continua na lista de compras, no CSV e nos totais, e a página diz quantos são. A venda por “KG” ou “UN” não é um
desses casos.</p>
<p>A mediana é o valor do meio: metade dos preços fica abaixo dela e metade acima. Entre o primeiro e o terceiro quartil fica a
metade central dos preços. Os quartis só aparecem com {MINIMO_PARA_QUARTIS} preços ou mais.</p>

{_secao_do_ipca(ipca) if ipca else ""}{_secao_da_anp(manifesto["anp"]) if "anp" in manifesto else ""}<h2 id="valor-atipico">Valor atípico</h2>
<p>É uma marca estatística, não uma conclusão sobre a compra. A regra compara o logaritmo de cada preço com os quartis do grupo e
marca o que passa de {multiplo} vezes a distância entre eles. Vale para grupos com {MINIMO_PARA_REGRA} preços ou mais. O múltiplo
{multiplo} é uma escolha: um número menor marcaria mais preços, e um maior, menos.</p>
<p>Na investigação, sorteamos 56 preços que passavam de 1,5 ou de 3 vezes essa distância (41 passavam de 3) e lemos o registro
original de cada um. As causas, da mais comum para a menos comum:</p>
<ol>{causas}</ol>
<p>Em alguns, o registro não permitiu dizer a causa. Erro de digitação e diferença de quantidade não apareceram nesses 56, mas
continuam possíveis. O valor atípico fica nas contas: a mediana e os quartis quase não mudam com ele.</p>

<h2 id="unidade-a-conferir">Unidade a conferir</h2>
<p>É um aviso de que o preço pode ser de outra unidade. Aparece em dois casos, também só em grupos com {MINIMO_PARA_REGRA} preços
ou mais:</p>
<ul>
<li>a unidade é uma embalagem com várias peças ou medidas, o preço é no máximo {parcela(precos.PRECO_MAXIMO_DA_PECA).replace(",0", "")}
da mediana e, multiplicado pela capacidade, chega perto dela (até {numero(precos.TOLERANCIA_DA_EMBALAGEM)} vez para mais ou para menos);</li>
<li>a quantidade é 1 e o preço é de {numero(precos.VEZES_DO_LOTE)} vezes a mediana ou mais, como quando o lote inteiro é lançado como
uma unidade.</li>
</ul>
<p>O preço marcado continua nas contas e na tabela. A regra não alcança o caso contrário, o da caixa lançada como a embalagem menor,
quando a quantidade é maior que 1. Se são muitas caixas, o grupo leva o aviso de <a href="#patamares">dois patamares</a>.</p>

<h2 id="patamares">Dois patamares e faixa larga</h2>
<p>São avisos sobre o grupo inteiro, quando a mediana junta preços muito distantes:</p>
<ul>
<li><strong>Dois patamares:</strong> os preços formam dois blocos, com quase nada no meio. Vale para grupos com {MINIMO_PARA_REGRA} preços
ou mais, quando cada bloco tem pelo menos {precos.MINIMO_NO_PATAMAR} preços e um décimo do total, a mediana de um é {precos.FAIXA_MAXIMA} vezes a do outro ou
mais, e no máximo um décimo dos preços fica no terço do meio entre as duas. O corte é o ponto que mais separa os dois blocos, em
escala de proporção.</li>
<li><strong>Faixa larga:</strong> não há dois blocos claros, mas o terceiro quartil passa de {precos.FAIXA_MAXIMA} vezes o primeiro. Vale para grupos com
{MINIMO_PARA_QUARTIS} preços ou mais.</li>
</ul>
<p>O aviso não sabe a causa. Pode ser a caixa fechada lançada como unidade, como a de 48 copos de água no lugar de um copo, ou um código
que reúne produtos diferentes, como pneus de várias medidas.</p>
<p>O selo “outro patamar” marca as compras do bloco com menos preços, ou do mais caro, se os dois têm o mesmo número. Ele não diz qual dos dois
está certo, nem que a compra foi cara. Todos os preços continuam nas contas. A marca está nas páginas e no CSV; o Parquet não a traz.</p>

<h2 id="fornecedores">Quem fornece, e quem fica sem nome</h2>
<p>Só é identificada a pessoa jurídica confirmada no cadastro do CNPJ da Receita Federal{edicao}: pelo CNPJ nas páginas de material e
de órgão, e com a razão social na <a href="#paginas-de-fornecedor">página dela</a>, na lista de fornecedores e nos arquivos para baixar.
Os demais aparecem pela classe, com o número de fornecedores diferentes e a parcela dos preços:</p>
<ul>
<li><strong>pessoa física</strong>;</li>
<li><strong>empresário individual</strong>, que inclui o MEI, porque a razão social costuma ser o nome da pessoa;</li>
<li><strong>CNPJ de uma pessoa</strong>, como a sociedade limitada de um sócio só;</li>
<li><strong>sem confirmação de pessoa jurídica</strong>, quando o CNPJ não está no cadastro usado, falta informação para
decidir ou o nome saiu a pedido. O pedido atendido fica junto dos outros casos para não apontar quem o fez;</li>
<li><strong>fornecedor estrangeiro</strong>, <strong>identificador não reconhecido</strong> e <strong>não identificado</strong>,
quando não há CNPJ para conferir.</li>
</ul>
<p>Basta um sinal de que há uma pessoa só para o nome sair, no cadastro, na compra ou na razão social. Se uma filial fica sem nome
por esse motivo, as outras também ficam. Se a compra não traz a razão social de uma filial, só ela fica sem nome. Cada CNPJ conta como
um fornecedor, e a filial tem o seu. Onde o identificador não aponta um fornecedor só, cada registro conta como um.
Quando a compra traz mais de uma razão social para o mesmo CNPJ, vale a do cadastro.</p>
<p>O nome dos sócios não é usado nem guardado. Quando um nome sai a pedido, o preço, a quantidade e o órgão continuam no acervo, e o
registro original continua na fonte.</p>
<h3 id="marca-omitida">Marca omitida</h3>
<p>Às vezes o campo da marca traz o nome ou o documento do próprio fornecedor. A marca é omitida quando:</p>
<ul>
<li>traz 11 dígitos ou mais, que podem ser um CPF ou um CNPJ, ou o CNPJ com letras de uma empresa que não aparece com nome;</li>
<li>traz o documento ou a raiz do CNPJ de um fornecedor que fica sem nome;</li>
<li>traz o nome de um fornecedor que fica sem nome;</li>
<li>traz uma palavra em comum com a razão social de quem vendeu e não é identificado;</li>
<li>o nome do fornecedor foi retirado daquele registro a pedido, seja qual for a marca.</li>
</ul>
<p>Isso também esconde algumas marcas legítimas. Nesta carga foram {plural(manifesto["marcas_omitidas"], "marca omitida", "marcas omitidas")}.</p>
<p>Quando a marca repete a razão social de uma empresa que aparece com nome, ela não é omitida. As páginas de material e de órgão, que trazem o
fornecedor só pelo CNPJ, escrevem “nome do fornecedor” no lugar, e os arquivos trazem o que a fonte publicou.</p>

<h2 id="conferencia">Conferência</h2>
<p>A cada geração, os registros coletados são comparados com os gravados, material por material, em quantidade e na soma de preço vezes
quantidade. Se um deles não bate, o site não é gerado. Nesta carga: {inteiro(conciliacao["linhas_lidas"])} linhas lidas,
{inteiro(conciliacao["repetidas"])} repetidas em mais de uma consulta e {inteiro(conciliacao["registros_gravados"])} registros gravados.{conferidos}
O resultado está na <a href="dados/conciliacao.json">conciliação</a>.</p>
<p>O CSV usa ponto e vírgula e vírgula decimal, abre direto na planilha em português e traz até {inteiro(LINHAS_NO_CSV)} registros por
material, os mais recentes. A página mostra as {COMPRAS_RECENTES} compras mais recentes de cada grupo. O Parquet traz todas.</p>

<h2 id="qualidade">Qualidade dos dados publicados</h2>
<p>{O_QUE_MEDE} Os resultados estão em <a href="qualidade.html">Qualidade dos dados</a>.</p>
<ul>
<li><strong>Critério confirmado:</strong> registros em que a fonte permite confirmar o preço unitário. Os outros são por maior desconto,
que é uma forma de compra e não uma falha, ou têm o critério vazio ou não confirmado.</li>
<li><strong>Unidade utilizável:</strong> registros com unidade informada e sem a marca de unidade a conferir. Um registro sem unidade
conta só nesse grupo, mesmo que tenha a marca. Onde a marca não é calculada,
por falta de preços no grupo, pelo critério ou pela embalagem sem a capacidade ou sem a medida, a unidade informada conta como utilizável,
e a página diz quantos são.</li>
<li><strong>Campo preenchido:</strong> data da compra, UF, município, unidade, capacidade e marca. A fonte sempre traz um número na
capacidade, e zero é o normal na venda por quilo ou por unidade. Por isso ela só conta na embalagem que vem com uma medida, e aí zero é
falta.</li>
<li><strong>Marca:</strong> a omitida por este site conta como preenchida, porque a falta não é da fonte. Só pontuação, como um traço, conta
como vazia. Textos como “não se aplica” contam como preenchidos, porque a regra não interpreta o que está escrito.</li>
<li><strong>Idade:</strong> dias entre a data da compra e o fim da coleta daquela classe, no horário de Brasília. A fonte
não informa quando o registro foi publicado, e por isso o atraso de publicação não é medido.</li>
</ul>
<p>Cada unidade compradora só aparece com {MINIMO_DE_REGISTROS} registros ou mais. Não há nota, peso nem ordem por resultado.</p>

<h2 id="orgaos">Órgãos e órgãos parecidos</h2>
<p>{orgaos.O_QUE_COMPARA} As páginas estão em <a href="orgaos.html">Órgãos</a>.</p>
<ul>
<li><strong>Quem tem página:</strong> a unidade compradora com {MINIMO_DE_REGISTROS} registros ou mais nesta carga. As outras continuam nas
páginas dos materiais e nos arquivos.</li>
<li><strong>Órgãos parecidos:</strong> as outras unidades compradoras da mesma esfera e da mesma UF que compraram o mesmo código na mesma
unidade de fornecimento. São precisos {orgaos.MINIMO_DE_PARES} órgãos e {orgaos.MINIMO_DE_PRECOS_DOS_PARES} preços. Se não houver, valem os
da mesma esfera no Brasil, com o mesmo mínimo. Os órgãos no exterior (EX) podem consultar esse grupo nacional, mas seus preços não entram
nos grupos de pares. Se ainda faltar, a página diz “{orgaos.SEM_PARES}” e não compara.</li>
<li><strong>O próprio órgão fica fora dos pares</strong>, para não ser comparado consigo mesmo.</li>
<li><strong>Quais preços entram:</strong> os que as estatísticas usam e em que a unidade não deixa dúvida. Ficam fora o registro sem unidade,
o que tem a marca de unidade a conferir e a embalagem sem a capacidade. Na página do material, o preço com a marca continua nas contas,
porque o grupo tem {MINIMO_PARA_REGRA} preços ou mais. Aqui o órgão pode ter um preço só, e um engano de unidade mudaria tudo.</li>
<li><strong>Valor atípico:</strong> continua na conta, e a página avisa quando há algum entre os preços do órgão.</li>
<li><strong>Razão:</strong> a mediana do órgão dividida pela dos pares. A faixa vai do primeiro ao terceiro quartil dos preços dos pares, e
um par com mais compras pesa mais.</li>
<li><strong>Faixa dos pares larga demais:</strong> quando o terceiro quartil passa de {orgaos.FAIXA_MAXIMA} vezes o primeiro, os próprios pares
já não informam a mesma coisa, como quando uns lançam a peça e outros a caixa. A razão não é calculada.</li>
<li><strong>Confira a unidade:</strong> a razão é de {numero(orgaos.DIFERENCA_A_CONFERIR)} vezes ou mais, para cima ou para baixo. Uma diferença
desse tamanho costuma ser de unidade ou de produto. Abra o registro original antes de tirar qualquer conclusão.</li>
<li><strong>Fornecedores:</strong> quem é identificado aparece pelo CNPJ, com o número de registros. Os outros aparecem só pela classe e pelos registros,
sem dizer quantos fornecedores são: quando os registros vêm de uma publicação anterior, não há como saber.</li>
</ul>
<p>Mesma esfera e mesma UF não querem dizer mesmo porte, mesma distância nem mesmo volume. {datas_diferentes}, e a página mostra os anos de cada lado. Uma razão longe de 1 é um motivo para abrir o registro original, não uma conclusão.</p>

<h2 id="paginas-de-fornecedor">Páginas de fornecedor</h2>
<p>{perfil.QUEM_ENTRA} As páginas estão em <a href="fornecedores.html">Fornecedores</a>, com a contagem de quem não está na lista.</p>
<ul>
<li><strong>Uma página por CNPJ:</strong> cada filial tem a sua, e os registros de uma não são somados aos da outra.</li>
<li><strong>Fora dos buscadores:</strong> a lista de fornecedores e as páginas de cada fornecedor pedem para não aparecer em resultados de
busca, porque a razão social pode ter o sobrenome dos sócios. As outras páginas do site aparecem normalmente. Por isso, nas de material e de
órgão quem vendeu aparece só pelo CNPJ, com o link para a página dele. Os arquivos para baixar trazem a razão social.</li>
<li><strong>Mediana deste fornecedor e mediana de todos:</strong> os preços do mesmo código e da mesma unidade de fornecimento que entram nas
estatísticas. A de todos é a da página do material e inclui os preços do próprio fornecedor. Quando ele é o único do grupo, as duas são
iguais, e a tabela diz isso.</li>
<li><strong>Quando a mediana de todos não aparece:</strong> se o registro não informa a unidade, não dá para dizer que ela é a mesma. Se falta a
capacidade da embalagem ou a medida dela, nenhuma das duas medianas aparece, porque o preço fica fora das contas.</li>
<li><strong>Uma mediana maior ou menor que a outra não diz por quê.</strong> Lote, entrega, prazo, data, marca e especificação mudam o preço. O
site não calcula razão, posição nem nota de fornecedor.</li>
<li><strong>Não há soma de valores.</strong> O preço vezes a quantidade não é somado por fornecedor, porque um engano de unidade num registro
só mudaria o total inteiro.</li>
</ul>

{_secao_de_licencas(manifesto)}<h2 id="reportar">Reportar um erro ou pedir a retirada de um dado</h2>
{_canal(canal, canal_retirada)}{mantenedor}
<p>Para um erro, diga o endereço da página, o código e a data da compra. Se o erro está no registro original, só o órgão que comprou
pode corrigir, e a página muda na coleta seguinte. Para pedir a retirada de um dado seu, basta apontar a página: não mande CPF nem
outro documento.</p>'''
    descricao = ("Como o site compara preços de compras públicas: o que entra nas contas, valor atípico, unidade a conferir, dois patamares de preço, "
                 "quem aparece com nome, licenças das fontes e como avisar um erro.")
    return pagina(f"Metodologia | {NOME}", corpo, atual="metodologia.html",
                  procedencia=procedencia_do(manifesto, manifesto["coleta_fim"]), descricao=descricao)


def pagina_nao_encontrada(indice: dict, url_base: str) -> str:
    """O GitHub Pages devolve esta página no próprio endereço pedido, em qualquer pasta, e por isso os links partem da raiz do domínio."""
    raiz = f"{urlsplit(url_base).path}/"
    corpo = f'''<h1>Página não encontrada</h1>
<p class="guia">O endereço pode estar errado, ou a página pode ter saído do site numa carga nova.</p>
<ul>
<li><a href="{raiz}index.html">Buscar um material pelo nome ou pelo código</a></li>
<li><a href="{raiz}materiais.html">Ver a lista de materiais</a></li>
<li><a href="{raiz}orgaos.html">Procurar um órgão</a></li>
</ul>
<p>Chegou aqui por um link deste site? <a href="{raiz}metodologia.html#reportar">Avise</a> que ele está quebrado.</p>'''
    return pagina(f"Página não encontrada | {NOME}", corpo, raiz=raiz, procedencia=procedencia_do(indice, indice["coleta_fim"]),
                  nos_buscadores=False)


# ---------- buscadores e prévia de link ----------

def _na_cabeca(conteudo: str, marcas: str) -> str:
    return conteudo.replace("</head>", f"{marcas}</head>", 1)


def _endereco_publico(nome: str, url_base: str) -> str:
    return f'{url_base}/{"" if nome == "index.html" else nome}'


def _com_endereco(conteudo: str, nome: str, url_base: str) -> str:
    """O endereço oficial da página, que junta as visitas a `/` e a `/index.html`, e a prévia de quem compartilha o link."""
    endereco = e(_endereco_publico(nome, url_base))
    return _na_cabeca(conteudo, f'''<link rel="canonical" href="{endereco}">
<meta property="og:url" content="{endereco}">
<meta property="og:type" content="website">
<meta property="og:image" content="{e(url_base)}/{CARTAO}">
<meta name="twitter:card" content="summary_large_image">
''')


def mapa_do_site(coletas: Mapping[str, str], url_base: str) -> str:
    """O `sitemap.xml`, com o endereço de cada página e a data da coleta que a formou."""
    mapa = ElementTree.Element("urlset", {"xmlns": "http://www.sitemaps.org/schemas/sitemap/0.9"})
    for nome, coleta in coletas.items():
        url = ElementTree.SubElement(mapa, "url")
        ElementTree.SubElement(url, "loc").text = _endereco_publico(nome, url_base)
        ElementTree.SubElement(url, "lastmod").text = coleta[:10]
    ElementTree.indent(mapa, "")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{ElementTree.tostring(mapa, encoding="unicode")}\n'


# ---------- geração ----------

def canal_valido(canal: str | None) -> str | None:
    """O canal de erro é um endereço https simples, ou nada."""
    if canal is None:
        return None
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?:/[A-Za-z0-9._~/?=&%-]*)?", canal):
        raise ValueError("O canal para reportar erro precisa ser um endereço https")
    return canal


def responsavel_valido(texto: str | None) -> str | None:
    """Identificação opcional de quem mantém o site: uma linha simples, até MAXIMO_RESPONSAVEL caracteres, ou nada."""
    if texto is None or texto == "":
        return None
    if not isinstance(texto, str):
        raise ValueError("A identificação de quem mantém o site precisa ser texto")
    if any(ord(caractere) < 32 or ord(caractere) == 127 for caractere in texto):
        raise ValueError("A identificação de quem mantém o site não pode ter quebra de linha nem caractere de controle")
    limpo = texto.strip()
    if not limpo:
        raise ValueError("A identificação de quem mantém o site não pode ficar só com espaços")
    if len(limpo) > MAXIMO_RESPONSAVEL:
        raise ValueError(f"A identificação de quem mantém o site pode ter até {MAXIMO_RESPONSAVEL} caracteres")
    return limpo


def verificacao_valida(codigo: str | None) -> str | None:
    """O código que o Google Search Console dá para provar quem cuida do site, ou nada. É só o valor de `content`, sem a marcação."""
    if codigo is None or codigo == "":
        return None
    if not _VERIFICACAO.fullmatch(codigo):
        raise ValueError("O código de verificação do Google é só o valor de content, com letras, algarismos, hífen e sublinhado")
    return codigo


def _ler(caminho: Path):
    return json.loads(caminho.read_text(encoding="utf-8"))


def gerar_site(pasta: Path, canal: str | None = None, canal_retirada: str | None = None, url_base: str | None = None,
               responsavel: str | None = None, verificacao_google: str | None = None) -> int:
    """Escreve as páginas ao lado de `dados/`, lendo só o que está lá. Devolve o número de páginas.

    Com `url_base`, as páginas que os buscadores podem ler ganham o endereço oficial e a prévia de link, e saem o mapa do site e a página
    de endereço errado. Os links entre as páginas continuam relativos.
    """
    canal = canal_valido(canal)
    canal_retirada = canal_valido(canal_retirada)
    responsavel, verificacao_google = responsavel_valido(responsavel), verificacao_valida(verificacao_google)
    url_base, dados = novidades.url_base_valida(url_base), pasta / "dados"
    entradas = novidades.conferir(_ler(dados / "novidades.json"))
    indice, manifesto, conciliacao, qualidade, dos_orgaos, dos_fornecedores = (
        _ler(dados / f"{nome}.json") for nome in ("indice", "manifesto", "conciliacao", "qualidade", "orgaos", "fornecedores"))
    paginas = {"index.html": pagina_inicial(indice), "materiais.html": pagina_dos_materiais(indice),
               "orgaos.html": pagina_dos_orgaos(dos_orgaos), "fornecedores.html": pagina_dos_fornecedores(dos_fornecedores),
               "qualidade.html": pagina_da_qualidade(qualidade),
               "dados.html": pagina_dos_dados(manifesto, conciliacao, entradas, url_base),
               "feed.xml": feed_de_novidades(entradas, url_base),
               "metodologia.html": pagina_da_metodologia(manifesto, conciliacao, canal, canal_retirada, responsavel)}
    destinos: dict[tuple[str, int, str], str] = {}
    coletas: dict[str, str] = {}
    tem_desempate = False
    for material in indice["materiais"]:
        if not _PDM.fullmatch(material["pdm"]):
            raise ValueError("O índice traz um PDM que não é numérico")
        conteudo = _ler(dados / "pdm" / f'{material["pdm"]}.json')
        for chave, destino in _destinos_do_material(conteudo).items():
            destinos[chave] = destino
            if destino != f"../material/{chave[0]}.html#{ancora(chave[1], chave[2])}":
                tem_desempate = True
        do_material = {f'{material["pdm"]}.html': pagina_do_material(conteudo), **paginas_das_combinacoes(conteudo)}
        paginas.update({f"material/{nome}": pronta for nome, pronta in do_material.items()})
        coletas.update({f"material/{nome}": conteudo["coleta"] for nome in do_material})
    opcoes_de_destino = {"destinos": destinos} if tem_desempate else {}
    for orgao in dos_orgaos["orgaos"]:
        if not orgaos.codigo_valido(orgao["uasg"]):
            raise ValueError("O índice traz uma unidade compradora com código fora do formato")
        paginas[f'orgao/{orgao["uasg"]}.html'] = pagina_do_orgao(_ler(dados / "orgao" / f'{orgao["uasg"]}.json'), **opcoes_de_destino)
    for fornecedor in dos_fornecedores["fornecedores"]:
        if not perfil.codigo_valido(fornecedor["cnpj"]):
            raise ValueError("O índice traz um fornecedor sem CNPJ válido")
        paginas[f'fornecedor/{fornecedor["cnpj"]}.html'] = pagina_do_fornecedor(
            _ler(dados / "fornecedor" / f'{fornecedor["cnpj"]}.json'), **opcoes_de_destino)
    if verificacao_google:
        paginas["index.html"] = _na_cabeca(paginas["index.html"], f'<meta name="google-site-verification" content="{e(verificacao_google)}">\n')
    if url_base:
        abertas = [nome for nome, conteudo in paginas.items() if nome.endswith(".html") and FORA_DOS_BUSCADORES not in conteudo]
        paginas.update({nome: _com_endereco(paginas[nome], nome, url_base) for nome in abertas})
        paginas["sitemap.xml"] = mapa_do_site({nome: coletas.get(nome, manifesto["coleta_fim"]) for nome in abertas}, url_base)
        paginas["404.html"] = pagina_nao_encontrada(indice, url_base)
    for estatico in sorted(ESTATICOS.iterdir()):
        if estatico.suffix == ".png":
            shutil.copyfile(estatico, pasta / estatico.name)
        else:
            paginas[estatico.name] = estatico.read_text(encoding="utf-8")
    for subpasta in ("material", "orgao", *(["fornecedor"] if dos_fornecedores["fornecedores"] else [])):
        (pasta / subpasta).mkdir(exist_ok=True)
    for nome, conteudo in paginas.items():
        (pasta / nome).write_text(conteudo, encoding="utf-8", newline="\n")
    return sum(1 for nome in paginas if nome.endswith(".html"))
