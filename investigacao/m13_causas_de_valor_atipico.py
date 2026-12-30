"""Medição 13: causa provável dos valores atípicos, numa amostra dos preços marcados.

População: os preços da parte 3 da medição 5 (30 códigos sorteados, primeira página de cada)
que entram na regra de valor atípico. São só as compras de critério confirmado como preço
unitário, em grupos de mesmo código e mesma unidade com pelo menos 20 preços: os 4.236 preços
sobre os quais o plano calcula as parcelas marcadas.

Sorteio: com semente fixa, 30 preços entre os marcados com o múltiplo 1,5 e 30 entre os
marcados com o múltiplo 3. Todo preço marcado com 3 também é marcado com 1,5, então um preço
pode cair nos dois sorteios. Ele é lido uma vez e conta nos dois.

Registro original: o item da compra no módulo de contratações do Compras.gov.br (Lei 14.133),
consultado pelo identificador da compra e do item. Se a compra não está nele, o item no módulo
legado de pregões, consultado pelo identificador da compra. Os dois trazem o que o órgão
escreveu (descrição, unidade, quantidade, valor unitário estimado) e o valor do resultado. A
tabela leva também o objeto da compra e a marca, que vêm no registro da pesquisa de preços, e
o link da compra no PNCP quando existe, para conferir à mão. Nomes de fornecedor e de servidor
que vêm nas respostas não entram na tabela.

Classificação: leitura de cada registro original, feita uma vez e gravada em CAUSAS, com a
evidência em uma frase. O script confere que toda linha sorteada tem uma causa da lista e que
nenhuma causa sobra sem linha. Os indicadores numéricos da tabela saem do script e servem para
conferir a leitura. Causas:

- unidade: o preço é de outra unidade que a informada. Caixa, fardo ou pacote registrado como
  a embalagem menor; preço por rolo, lâmina ou grama numa unidade maior; ou o lote inteiro
  registrado com quantidade 1. Aparece na unidade, na marca, na quantidade ou na conta com a
  mediana do grupo;
- digitação: casas decimais ou zeros a mais ou a menos, ou o total no lugar do unitário com a
  quantidade mantida;
- especificação: o que foi comprado é outro produto ou serviço, visível na descrição, no objeto
  da compra ou na marca;
- quantidade: o preço acompanha uma quantidade muito diferente da usual;
- preço real: registro coerente e valor crível para o produto descrito; nada nele aponta erro
  ou outro produto;
- não deu para saber: registro coerente, mas o valor é difícil de crer para o produto descrito
  e nada nele indica a causa, ou o registro não permite escolher entre duas causas.

"Crível" é julgamento de quem leu, explicado na evidência. É uma leitura de registro, não uma
verificação com o órgão: "preço real" quer dizer que o registro não mostra erro nem outro
produto, não que o preço tenha sido conferido.

Rodar: python -m investigacao.m13_causas_de_valor_atipico
"""
from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter, defaultdict

from investigacao import estatistica
from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import privacidade
from investigacao.amostra import SEMENTE, gerador
from investigacao.comum import COMPRAS, PASTA_RESULTADOS, Medicao, gravar, proporcao
from investigacao.documento import cnpj_valido, normalizar_documento
from investigacao.m05_precos import PRECO_UNITARIO, baixar_precos, classe_do_criterio, unidade_de
from investigacao.m09_prova_de_conceito import link_da_compra
from investigacao.texto import gerar_csv, url_segura

ITEM_POR_ID = COMPRAS + "/modulo-contratacoes/2.1_consultarItensContratacoes_PNCP_14133_Id"
ITENS_DE_PREGAO_LEGADO = COMPRAS + "/modulo-legado/4.1_consultarItensPregoes_Id"
MODULO_CONTRATACOES = "contratações (Lei 14.133)"
MODULO_LEGADO = "legado (pregões)"
SORTEADOS_POR_MULTIPLO = 30
MULTIPLOS = (1.5, 3.0)
TAMANHO_DO_TRECHO = 240

UNIDADE = "unidade"
DIGITACAO = "digitação"
ESPECIFICACAO = "especificação"
QUANTIDADE = "quantidade"
PRECO_REAL = "preço real"
NAO_DEU = "não deu para saber"
CAUSAS_POSSIVEIS = (UNIDADE, DIGITACAO, ESPECIFICACAO, QUANTIDADE, PRECO_REAL, NAO_DEU)
# Para escolher o múltiplo: a marcação ajuda quando o preço não se compara com o grupo (unidade errada,
# valor mal registrado, outro produto) e só atrapalha quando o preço é comparável e apenas está longe.
NAO_COMPARAVEL = (UNIDADE, DIGITACAO, ESPECIFICACAO)
COMPARAVEL = (QUANTIDADE, PRECO_REAL)

# Leitura do registro original de cada preço sorteado: idCompraItem -> (causa, evidência).
# Valores em reais. "Mediana" é a do grupo de mesmo código e unidade.
CAUSAS: dict[str, tuple[str, str]] = {
    "0700140590042202500001": (ESPECIFICACAO, "Objeto: placa de rede de 10 Gb com 4 portas SFP+ para servidor Lenovo; o código "
                               "é de placa PCI 10/100/1000. A pesquisa mostra 2.530, o estimado; o homologado é 1.880."),
    "0700140590042202500002": (ESPECIFICACAO, "Mesma compra: placa de 10 Gb, transceptor e cabo de fibra para servidor, no código "
                               "de placa PCI 10/100/1000. A pesquisa mostra 556, o estimado; o homologado é 230."),
    "1021460500024202600067": (PRECO_REAL, "Caixa com 100, como o grupo, a 57,72 (0,58 por lâmina), com estimado de 84,21. "
                               "Item ainda em andamento no registro original."),
    "1200060590043202500074": (PRECO_REAL, "Faca de pão de 30 cm a 63,98, homologado igual, estimado 81,50. Descrição igual à "
                               "do catálogo; valor crível para faca profissional."),
    "1501820590031202600055": (PRECO_REAL, "Caixa com 100 a 59,00, estimado 59,48. Item ainda em andamento no registro original."),
    "1531660500005202200064": (PRECO_REAL, "Jaleco de brim a 59,90, homologado igual, estimado 68,71. Valor crível; a mediana "
                               "do grupo (14,95) é que é baixa para jaleco."),
    "1550090590041202400040": (ESPECIFICACAO, "Objeto: instrumental de cirurgia vascular de hospital universitário; estimado "
                               "1.510,62 por unidade, 33 vezes a mediana. Pinça de outro modelo dentro do código."),
    "1550120590133202400079": (ESPECIFICACAO, "Objeto: instrumentais de cirurgia cardíaca; estimado 480, homologado 340,09. "
                               "Pinça de outro modelo dentro do código."),
    "1559070590033202500047": (PRECO_REAL, "Homologado 14,88, abaixo do estimado de 99,35, com total coerente. Valor crível "
                               "para pinça simples; lance baixo na disputa."),
    "1581440500002202300267": (PRECO_REAL, "Faca de pão de 30 cm a 55,63, igual ao estimado e ao homologado no módulo legado. "
                               "Valor crível para faca profissional."),
    "1584230590001202600039": (ESPECIFICACAO, "O código descreve limpador de ponta de ferro de solda com suporte; a compra é de "
                               "laboratório de eletrotécnica, com estimado de 40,65. A mediana de 1,48 indica que o grupo é "
                               "quase todo esponja de aço comum."),
    "1600200500014202300031": (ESPECIFICACAO, "Estimado 3.188,88 e homologado 1.800 por unidade, 40 a 70 vezes a mediana, marca "
                               "informada Innolcon. O órgão pediu um instrumento muito diferente de pinça de dissecção comum."),
    "1600860590025202400016": (ESPECIFICACAO, "O campo marca traz 'BLUSA DE MANGA LONGA'; o código é de jaleco de manga curta. "
                               "Estimado 192,50, homologado 80."),
    "1601990590011202400057": (PRECO_REAL, "Caixa com 100 a 365 (3,65 por lâmina), estimado 369,53; a unidade se confirma no "
                               "campo marca ('cx c/100'). Nada no registro aponta erro."),
    "1604090500005202300012": (NAO_DEU, "Pé de cabra a 506,86, igual ao estimado e ao homologado, 13 vezes a mediana. O "
                               "registro não diz se é ferramenta maior ou especial; a descrição é a do catálogo."),
    "1940280500002202300129": (NAO_DEU, "Corrente de motosserra: estimado 2.798,67, homologado 1.690 por unidade (a pesquisa "
                               "mostra 1.716), 17 vezes a mediana. O registro não diz se é corrente avulsa ou rolo."),
    "2570280500050202300046": (PRECO_REAL, "Argamassa a 53, estimado 55,94, homologado igual; entrega em polos base de saúde "
                               "indígena no Amazonas. Valor crível com frete para área remota."),
    "4565780590003202600185": (PRECO_REAL, "Caixa com 100 a 11 (0,11 por lâmina), estimado 25,86, total coerente. Lance baixo "
                               "na disputa."),
    "9260380590135202400006": (UNIDADE, "Fardo de 64 rolos a 0,83 e 40.000 fardos: 0,83 vezes 64 dá 53,12, dentro do grupo. "
                               "Preço e quantidade são por rolo."),
    "9268190690042202400002": (UNIDADE, "Quantidade 1 a 8.500, com estimado de 10.106,45, numa compra de material de limpeza "
                               "e alimentos. É o valor de um lote registrado como uma unidade."),
    "9269220690283202500002": (UNIDADE, "Quantidade 1 a 556,82, igual ao estimado, 47 vezes a mediana da caixa com 12 rolos. "
                               "É o valor de um lote registrado como uma caixa."),
    "9269950590008202400069": (UNIDADE, "Caixa com 100 a 0,37 e 1.000 caixas: 0,37 vezes 100 dá 37, perto do grupo. Preço e "
                               "quantidade são por lâmina."),
    "9279960590374202400046": (UNIDADE, "Embalagem de 400 g a 5,44, estimado 7,89; 5,44 vezes 4 dá 21,76, perto da mediana "
                               "(22,02). O valor parece ser por 100 g."),
    "9293070590014202400010": (PRECO_REAL, "Espumadeira de alumínio de 50 cm a 83,23, igual ao estimado e ao homologado. "
                               "Valor crível para utensílio de cozinha industrial."),
    "9294730590002202600001": (NAO_DEU, "Microcomputador a 39.122, igual ao estimado, 7 vezes a mediana; item em andamento e "
                               "descrição só 'Microcomputador'. Pode ser estação de trabalho ou conjunto; o registro não diz."),
    "9307200590008202500001": (UNIDADE, "Um saco de 50 kg a 197.955, com estimado de 224.550: é o valor do lote (cerca de "
                               "4.800 sacos ao preço mediano) registrado como uma unidade."),
    "9801130590025202500006": (UNIDADE, "Marca Italac, leite em pó de supermercado, a 334 por embalagem de 400 g (15 vezes a "
                               "mediana), estimado 413,78. O valor é de uma caixa ou fardo."),
    "9801470590021202500043": (UNIDADE, "O campo marca traz 'CX'; 208 por embalagem de 400 g é 9 vezes a mediana, com "
                               "estimado de 321,24. O valor é de uma caixa."),
    "9804310590005202600033": (UNIDADE, "O campo marca traz 'ESPONJA DE AÇO FARDO': 162 é o valor de um fardo de esponja de "
                               "aço comum, registrado como unidade. Estimado zerado no registro original."),
    "9805430590010202500093": (PRECO_REAL, "Caixa com 100 a 55,90 (0,56 por lâmina), igual ao estimado e ao homologado."),
    "9805510500001202300011": (ESPECIFICACAO, "Objeto: manutenção de centrais de ar com peças e recarga de gás; 655 unidades a "
                               "340 é serviço ou peça, não o aparelho do código. Item cancelado na adjudicação, mas com preço "
                               "na pesquisa."),
    "9805510500001202300017": (ESPECIFICACAO, "Mesma compra de manutenção de centrais de ar: 260 unidades a 486. Item cancelado "
                               "na adjudicação, mas com preço na pesquisa."),
    "9805510500001202300023": (ESPECIFICACAO, "Mesma compra de manutenção de centrais de ar: 265 unidades a 160. O homologado "
                               "no módulo legado é 84, não 160."),
    "9805510500001202300041": (ESPECIFICACAO, "Mesma compra de manutenção de centrais de ar: 904 unidades a 159,99. Item "
                               "cancelado na adjudicação, mas com preço na pesquisa."),
    "9805930590002202400007": (ESPECIFICACAO, "Objeto: serviço continuado de manutenção de aparelhos de ar-condicionado; marca "
                               "informada 'Serviço'. 250 unidades a 151 é preço de serviço, não do aparelho."),
    "9807490590004202500037": (ESPECIFICACAO, "Marca Danone, a 179,80 por 400 g na merenda escolar, estimado 200, 8 vezes a "
                               "mediana. Valor provável de fórmula infantil especial, não de leite em pó comum."),
    "9812530590041202600010": (UNIDADE, "Um saco de 50 kg a 131.146, estimado 135.301,92, marca 'DIVERSOS': valor de um lote "
                               "(cerca de 3.200 sacos ao preço mediano) registrado como uma unidade."),
    "9812530590041202600011": (UNIDADE, "Mesma compra: um saco a 32.786,50, estimado 33.825,48, marca 'DIVERSOS'. Valor de um "
                               "lote registrado como uma unidade."),
    "9823370590016202400004": (UNIDADE, "Marca Vitarella, macarrão de supermercado, a 55,50 por pacote de 500 g (16 vezes a "
                               "mediana), estimado 71,80. O valor é de um fardo."),
    "9823370590016202400022": (UNIDADE, "Mesma compra e mesmo estimado (71,80): 64,40 por pacote de 500 g, 19 vezes a mediana. "
                               "O valor é de um fardo."),
    "9823810590020202500073": (UNIDADE, "Marca La Serenísima, leite em pó de supermercado, a 237,60 por 400 g (11 vezes a "
                               "mediana), estimado 287,34. O valor é de uma caixa ou fardo."),
    "9827050590014202500040": (UNIDADE, "Macarrão a 57,25 por pacote de 500 g, 17 vezes a mediana, estimado 85,63, para "
                               "restaurante popular. Mesma faixa de valor dos fardos de outra compra desta tabela."),
    "9835790590019202500075": (UNIDADE, "Marca CCGL, leite em pó de supermercado, a 300 por 400 g (14 vezes a mediana), "
                               "estimado 455,12. O valor é de uma caixa ou fardo."),
    "9837810590008202500021": (UNIDADE, "Marca Itambé, leite em pó de supermercado, a 495 por 300 g (26 vezes a mediana), "
                               "estimado 574,84, 8 unidades. O valor é de uma caixa ou fardo."),
    "9842730590048202500087": (PRECO_REAL, "Caixa com 100 a 15 (0,15 por lâmina), estimado 26,60, total coerente. Lance baixo "
                               "na disputa."),
    "9842870590034202500031": (NAO_DEU, "Faca de pão de 30 cm a 1,45, com estimado de 3,19: os dois são baixos demais para o "
                               "item do catálogo. Pode ser faca mais simples ou outra unidade; o registro não diz."),
    "9846750590235202400021": (NAO_DEU, "Estimado 9,00, perto da mediana; homologado 1,28 com total coerente (128). Pode ser "
                               "lance muito baixo, faca mais simples ou erro de digitação (12,80); o registro não diz."),
    "9858050590002202500012": (ESPECIFICACAO, "Objeto: fórmula infantil e suplementos nutricionais; marca informada Neocate LCP "
                               "400 g, fórmula de aminoácidos. Outro produto no código de leite em pó."),
    "9858330590019202400207": (PRECO_REAL, "Espumadeira a 55,03, homologado igual, estimado 64,74. Valor crível para utensílio "
                               "de cozinha industrial."),
    "9860010590920202400004": (UNIDADE, "Fardo de 64 a 0,66 e 17.000 fardos: 0,66 vezes 64 dá 42,24, perto da mediana (44,64). "
                               "Preço e quantidade são por rolo."),
    "9862190500320202600002": (UNIDADE, "Embalagem de 380 g a 0,0661 e 71.060 embalagens: 0,0661 vezes 380 dá 25,12, perto da "
                               "mediana (23,69). Preço e quantidade são por grama."),
    "9862910590299202500001": (UNIDADE, "Quantidade 1 a 844.935, estimado 979.203,68; o objeto inclui computadores, notebooks, "
                               "programas e suporte. É o valor do lote registrado como uma unidade."),
    "9874270500045202300050": (NAO_DEU, "Faca de pão de 30 cm a 2,00, com estimado de 5,62 e total coerente. Valor difícil de "
                               "crer para o item do catálogo; o registro não diz se é faca mais simples ou lance muito baixo."),
    "9879150500129202300004": (UNIDADE, "Quantidade 1 a 51.140, estimado 51.183,51; o objeto é aquisição e instalação de "
                               "aparelhos de ar-condicionado, no plural. Valor de um conjunto registrado como uma unidade."),
    "9885990590043202600044": (NAO_DEU, "Pé de cabra a 895, estimado 953, 22 vezes a mediana; compra de ferramentas manuais. "
                               "O registro não diz se é ferramenta maior ou especial."),
    "9885990590093202400034": (NAO_DEU, "Pé de cabra a 728, igual ao estimado, 18 vezes a mediana; compra de ferramentas "
                               "manuais do mesmo órgão. O registro não diz se é ferramenta maior ou especial."),
}

# CNPJ do órgão (numérico ou alfanumérico, em qualquer caixa), "-1-", sequencial de 6 dígitos e ano.
_NUMERO_DE_CONTROLE = re.compile(r"([0-9A-Za-z]{12}[0-9]{2})-[0-9]+-([0-9]{6})/([0-9]{4})")
NUMERO_OMITIDO, MARCA_OMITIDA = "[número omitido]", "[marca omitida]"
_SEP = privacidade._SEPARADOR
# O que sai do texto, nesta ordem: CNPJ com qualquer separador; CPF, pela regra única do projeto; CNPJ ou CPF dentro de um número maior; e a
# raiz do CNPJ com os dois pontos. Em "R$ 12.345.678,90" a vírgula mostra que é um valor.
_DOCUMENTOS_NO_TEXTO = (
    re.compile(rf"(?<!\d)\d{{2}}{_SEP}\d{{3}}{_SEP}\d{{3}}{_SEP}\d{{4}}{_SEP}\d{{2}}(?!\d)"),
    privacidade.FORMA_DE_CPF,
    re.compile(r"\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}|\d{3}\.?\d{3}\.?\d{3}-?\d{2}"),
    re.compile(r"(?<![\d.,])\d{2}\.\d{3}\.\d{3}(?!\d|[.,]\d)"))
# Com letras, só o verificador diz se é um CNPJ.
_TALVEZ_CNPJ_COM_LETRAS = re.compile(
    r"(?<![0-9A-Z])[0-9A-Z]{2}\.?[0-9A-Z]{3}\.?[0-9A-Z]{3}/?[0-9A-Z]{4}-?[0-9]{2}(?![0-9A-Z])", re.IGNORECASE)


def rotulo(multiplo: float) -> str:
    return f"{multiplo:g}".replace(".", ",")


def populacao(m: Medicao) -> list[dict]:
    """Preços avaliados pela regra nos códigos sorteados da medição 5, com os limites dos dois múltiplos."""
    m05 = json.loads((PASTA_RESULTADOS / "m05_precos.json").read_text(encoding="utf-8"))
    linhas = []
    for codigo in sorted(linha["codigo"] for linha in m05["codigos_sorteados"]["codigos"]):
        grupos = defaultdict(list)
        for registro in baixar_precos(m, codigo, paginas=1):
            if classe_do_criterio(registro) == PRECO_UNITARIO:
                grupos[unidade_de(registro)].append(registro)
        for unidade, registros in sorted(grupos.items()):
            precos = [registro.get("precoUnitario") for registro in registros]
            limites = {multiplo: estatistica.limites_de_valor_atipico(precos, multiplo) for multiplo in MULTIPLOS}
            if limites[MULTIPLOS[0]] is None:
                continue
            resumo = estatistica.resumo(precos)
            for registro in registros:
                preco = registro.get("precoUnitario")
                if not preco or preco <= 0:
                    continue  # a regra só avalia preços positivos
                linhas.append({"codigo": codigo, "unidade": unidade, "registro": registro, "grupo": resumo,
                               "limites": limites,
                               "marcado": {multiplo: estatistica.e_valor_atipico(preco, limites[multiplo])
                                           for multiplo in MULTIPLOS}})
    linhas.sort(key=lambda linha: (linha["codigo"], linha["unidade"], linha["registro"].get("idCompraItem") or "",
                                   linha["registro"].get("precoUnitario")))
    return linhas


def sortear(linhas: list[dict], multiplo: float) -> list[dict]:
    marcadas = [linha for linha in linhas if linha["marcado"][multiplo]]
    return gerador(SEMENTE, "valor-atipico", rotulo(multiplo)).sample(
        marcadas, min(SORTEADOS_POR_MULTIPLO, len(marcadas)))


def numero(valor) -> float | None:
    try:
        return float(valor) if valor not in (None, "") else None
    except (TypeError, ValueError):
        return None


def itens_da_resposta(m: Medicao, base: str, parametros: dict) -> list[dict]:
    """Os itens de uma consulta por identificador.

    200 sem itens, 204 e 404 dizem que não há item lá. Outro status é falha da consulta e interrompe a medição.
    """
    resposta = m.obter(base, parametros)
    if resposta.status not in (200, 204, 404):
        raise RuntimeError(f"Resposta {resposta.status} em {resposta.url}")
    if resposta.status != 200 or not resposta.corpo:
        return []
    corpo = resposta.json()
    if (corpo.get("totalPaginas") or 0) > 1:
        raise RuntimeError(f"Consulta por identificador com mais de uma página: {resposta.url}")
    return corpo.get("resultado") or []


def identificador_da_compra(registro: dict) -> str:
    """Os 17 primeiros dígitos de idCompraItem. O campo idCompra vem como número e perde o zero à
    esquerda quando a UASG começa com zero (070014 vira 70014)."""
    chave = str(registro["idCompraItem"])
    if not chave.isdigit() or len(chave) != 22:
        raise ValueError(f"idCompraItem fora do formato de 22 dígitos: {chave!r}")
    return chave[:-5]


def _resultado_unico(itens: list[dict], registro: dict, *, legado: bool = False) -> dict | None:
    """O mesmo item pode ter várias linhas. Não escolher pela ordem nem pelo preço que se quer conferir."""
    if len(itens) == 1:
        return itens[0]
    quantidade = numero(registro.get("quantidade"))
    if quantidade is None:
        return None
    campo = "quantidade_item" if legado else "quantidadeResultado"
    valor = "valor_homologado_item" if legado else "valorUnitarioResultado"
    codigo = registro.get("codigoItemCatalogo")
    candidatos = [item for item in itens
                  if numero(item.get(campo)) == quantidade and numero(item.get(valor)) is not None
                  and (legado or codigo is None or item.get("codItemCatalogo") is None
                       or numero(item["codItemCatalogo"]) == numero(codigo))]
    return candidatos[0] if len(candidatos) == 1 else None


def registro_original(m: Medicao, registro: dict) -> dict | None:
    """Item da compra no módulo de contratações ou, se não estiver lá, no legado. None se ausente ou ambíguo."""
    chave, compra = registro["idCompraItem"], identificador_da_compra(registro)
    itens = [item for item in itens_da_resposta(m, ITEM_POR_ID, {"tipo": "idCompra", "codigo": compra,
                                                                  "idCompraItem": chave})
             if item.get("idCompraItem") == chave]
    if itens:
        item = _resultado_unico(itens, registro)
        if item is None:
            return None
        return {"modulo": MODULO_CONTRATACOES,
                "descricao": item.get("descricaodetalhada") or item.get("descricaoResumida"),
                "unidade": item.get("unidadeMedida"), "quantidade": numero(item.get("quantidade")),
                "valor_unitario_estimado": numero(item.get("valorUnitarioEstimado")),
                "quantidade_resultado": numero(item.get("quantidadeResultado")),
                "valor_unitario_resultado": numero(item.get("valorUnitarioResultado")),
                "valor_total_resultado": numero(item.get("valorTotalResultado")),
                "situacao": item.get("situacaoCompraItemNome"),
                "link_pncp": link_do_pncp(item.get("numeroControlePNCPCompra"))}
    # O legado é consultado pela compra inteira: itens da mesma compra saem da mesma resposta.
    itens = [item for item in itens_da_resposta(m, ITENS_DE_PREGAO_LEGADO, {"id_compra": compra})
             if item.get("id_compra_item") == chave]
    if itens:
        item = _resultado_unico(itens, registro, legado=True)
        if item is None:
            return None
        return {"modulo": MODULO_LEGADO,
                "descricao": item.get("descricao_detalhada_item") or item.get("descricao_item"),
                "unidade": item.get("unidade_fornecimento"), "quantidade": numero(item.get("quantidade_item")),
                "valor_unitario_estimado": numero(item.get("valor_estimado_item")),
                "quantidade_resultado": None,
                "valor_unitario_resultado": numero(item.get("valor_homologado_item")),
                "valor_total_resultado": None,
                "situacao": item.get("situacao_item"), "link_pncp": None}
    return None


def link_do_pncp(numero_de_controle) -> str | None:
    """Link da compra no PNCP. O CNPJ do órgão passa pela normalização comum e precisa ser válido."""
    correspondencia = _NUMERO_DE_CONTROLE.fullmatch(str(numero_de_controle or ""))
    if not correspondencia or not cnpj_valido(correspondencia.group(1)):
        return None
    _, sequencial, ano = correspondencia.groups()
    cnpj = normalizar_documento(correspondencia.group(1))
    return url_segura(f"https://pncp.gov.br/app/editais/{cnpj}/{ano}/{int(sequencial)}", ("pncp.gov.br",))


def _sem_documentos(valor) -> str:
    """Texto da fonte sem sequências que pareçam CPF, CNPJ ou raiz de CNPJ."""
    texto = " ".join(str(valor or "").split())
    texto = _TALVEZ_CNPJ_COM_LETRAS.sub(lambda achado: NUMERO_OMITIDO if privacidade.cnpj_em_texto(achado[0]) else achado[0], texto)
    for desenho in _DOCUMENTOS_NO_TEXTO:
        texto = desenho.sub(NUMERO_OMITIDO, texto)
    return texto


def trecho(valor) -> str:
    """Texto da fonte sem documentos, encurtado."""
    texto = _sem_documentos(valor)
    return texto if len(texto) <= TAMANHO_DO_TRECHO else texto[:TAMANHO_DO_TRECHO - 1] + "…"


def marca_publica(valor) -> str:
    """A marca informada. Se traz documento ou tem a forma da firma de uma pessoa ("12.345.678 FULANO"), sai inteira: o resto pode ser o nome."""
    if NUMERO_OMITIDO in _sem_documentos(valor) or privacidade.sinal_de_uma_pessoa(nome=valor):
        return MARCA_OMITIDA
    return trecho(valor)


def arredondar(valor, casas: int = 4):
    return round(valor, casas) if isinstance(valor, float) else valor


def potencia_de_dez(razao: float) -> int | None:
    """Expoente k quando a razão fica a menos de 15% de 10^k, com k diferente de zero."""
    if not razao or razao <= 0:
        return None
    expoente = round(math.log10(razao))
    if expoente and abs(math.log10(razao) - expoente) < math.log10(1.15):
        return expoente
    return None


def linha_da_tabela(linha: dict, original: dict | None, sorteios: list[str]) -> dict:
    registro, grupo = linha["registro"], linha["grupo"]
    preco, mediana = registro["precoUnitario"], grupo["mediana"]
    quantidade = registro.get("quantidade")
    razao = preco / mediana
    saida = {
        "id_compra_item": registro["idCompraItem"],
        "sorteado_em": sorteios,
        "marcado_com_1_5": linha["marcado"][1.5],
        "marcado_com_3": linha["marcado"][3.0],
        "codigo": linha["codigo"],
        "unidade": linha["unidade"],
        "data_da_compra": registro.get("dataCompra"),
        "uf": registro.get("estado"),
        "esfera": registro.get("esfera"),
        "orgao": trecho(registro.get("nomeUasg")),
        "preco_unitario": preco,
        "quantidade": quantidade,
        "grupo_n": grupo["n"],
        "grupo_q1": arredondar(grupo["q1"]),
        "grupo_mediana": arredondar(mediana),
        "grupo_q3": arredondar(grupo["q3"]),
        "direcao": "acima" if razao > 1 else "abaixo",
        "razao_para_a_mediana": arredondar(razao),
        "razao_perto_de_potencia_de_10": potencia_de_dez(razao),
        "descricao_na_pesquisa_de_precos": trecho(registro.get("descricaoDetalhadaItem") or registro.get("descricaoItem")),
        "objeto_da_compra": trecho(registro.get("objetoCompra")),
        "marca": marca_publica(registro.get("marca")),
        "link_compras_gov_br": link_da_compra(registro),
        "registro_original_encontrado": original is not None,
    }
    if original is None:
        return saida
    estimado = original["valor_unitario_estimado"]
    resultado = original["valor_unitario_resultado"]
    total = original["valor_total_resultado"]
    return saida | {
        "original_modulo": original["modulo"],
        "original_descricao": trecho(original["descricao"]),
        "original_unidade": trecho(original["unidade"]),
        "original_quantidade": original["quantidade"],
        "original_valor_unitario_estimado": estimado,
        "original_quantidade_resultado": original["quantidade_resultado"],
        "original_valor_unitario_resultado": resultado,
        "original_valor_total_resultado": total,
        "original_situacao": original["situacao"],
        "estimado_sobre_a_mediana": arredondar(estimado / mediana) if estimado else None,
        "resultado_igual_ao_preco": resultado is not None and abs(resultado - preco) <= 0.005 * preco,
        "preco_vezes_quantidade_sobre_o_total": arredondar(preco * quantidade / total) if total and quantidade else None,
        "link_pncp": original["link_pncp"],
    }


def intervalo_de_wilson(acertos: int, total: int, z: float = 1.96) -> tuple[float, float] | None:
    """Intervalo de 95% para uma proporção (Wilson). Não corrige pela população finita nem pela
    concentração dos sorteados em poucos códigos: serve como ordem de grandeza."""
    if not total:
        return None
    p = acertos / total
    centro = (p + z * z / (2 * total)) / (1 + z * z / total)
    margem = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return round(max(0.0, centro - margem), 4), round(min(1.0, centro + margem), 4)


def resumo_das_causas(tabela: list[dict], filtro) -> dict:
    linhas = [linha for linha in tabela if filtro(linha)]
    contagem = Counter(linha["causa"] for linha in linhas)
    nao_comparavel = sum(contagem[causa] for causa in NAO_COMPARAVEL)
    comparavel = sum(contagem[causa] for causa in COMPARAVEL)
    return {"precos": len(linhas), "por_causa": {causa: contagem[causa] for causa in CAUSAS_POSSIVEIS},
            "nao_comparavel": nao_comparavel, "parcela_nao_comparavel": proporcao(nao_comparavel, len(linhas)),
            "intervalo_95_nao_comparavel": intervalo_de_wilson(nao_comparavel, len(linhas)),
            "comparavel": comparavel, "parcela_comparavel": proporcao(comparavel, len(linhas)),
            "intervalo_95_comparavel": intervalo_de_wilson(comparavel, len(linhas)),
            "nao_deu_para_saber": contagem[NAO_DEU],
            "codigos_distintos": len({linha["codigo"] for linha in linhas}),
            "por_direcao": dict(Counter(linha["direcao"] for linha in linhas))}


def conferir_causas(chaves: list[str]) -> list[str]:
    """Problemas entre as linhas sorteadas e CAUSAS: falta, sobra ou causa fora da lista."""
    problemas = [f"sem causa: {chave}" for chave in chaves if chave not in CAUSAS]
    problemas += [f"causa sem linha sorteada: {chave}" for chave in CAUSAS if chave not in chaves]
    problemas += [f"causa fora da lista em {chave}: {causa}" for chave, (causa, _) in CAUSAS.items()
                  if causa not in CAUSAS_POSSIVEIS]
    return problemas


def conferir_antes_de_publicar(saida, tabela: list[dict], registros: list[dict]) -> None:
    """Para se a saída trouxer CPF, marca com a forma da firma de uma pessoa, ou nome ou documento do fornecedor de um dos registros.

    Vale para o que vai a arquivo e para o que vai ao terminal. A mensagem não diz o que apareceu.
    """
    texto = json.dumps(saida, ensure_ascii=False)
    if (any(privacidade.FORMA_DE_CPF.search(parte) for parte in m16._textos_do_json(json.loads(texto)))
            or any(privacidade.sinal_de_uma_pessoa(nome=linha["marca"]) for linha in tabela)):
        raise m16.MedicaoInterrompida("O resultado traria um CPF ou a firma de uma pessoa; nada foi gravado")
    m16.conferir_sem_identificadores(texto, m16.agrupar_fornecedores(dict(enumerate(registros))))


def main() -> None:
    m = Medicao()
    linhas = populacao(m)
    sorteios = {multiplo: sortear(linhas, multiplo) for multiplo in MULTIPLOS}
    sorteado_em = defaultdict(list)
    for multiplo, escolhidas in sorteios.items():
        for linha in escolhidas:
            sorteado_em[id(linha)].append(rotulo(multiplo))
    distintas = sorted({id(linha): linha for escolhidas in sorteios.values() for linha in escolhidas}.values(),
                       key=lambda linha: linha["registro"]["idCompraItem"])
    chaves = [linha["registro"]["idCompraItem"] for linha in distintas]
    if len(set(chaves)) != len(chaves):
        raise RuntimeError("O mesmo item de compra foi sorteado em duas linhas diferentes; a chave de CAUSAS não basta.")

    tabela = [linha_da_tabela(linha, registro_original(m, linha["registro"]), sorteado_em[id(linha)])
              for linha in distintas]
    registros = [linha["registro"] for linha in distintas]
    conferir_antes_de_publicar(tabela, tabela, registros)
    problemas = conferir_causas(chaves)
    if problemas:
        sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps(tabela, ensure_ascii=False, indent=1))
        raise SystemExit("Classificação incompleta:\n" + "\n".join(problemas))
    for linha in tabela:
        linha["causa"], linha["evidencia"] = CAUSAS[linha["id_compra_item"]]

    marcados = {multiplo: sum(1 for linha in linhas if linha["marcado"][multiplo]) for multiplo in MULTIPLOS}
    resumo = {
        f"marcados_com_{rotulo(multiplo).replace(',', '_')}": resumo_das_causas(
            tabela, lambda linha, r=rotulo(multiplo): r in linha["sorteado_em"]) for multiplo in MULTIPLOS}
    resumo["sorteados_com_1_5_tambem_marcados_com_3"] = resumo_das_causas(
        tabela, lambda linha: "1,5" in linha["sorteado_em"] and linha["marcado_com_3"])
    resumo["sorteados_com_1_5_marcados_so_com_1_5"] = resumo_das_causas(
        tabela, lambda linha: "1,5" in linha["sorteado_em"] and not linha["marcado_com_3"])

    conteudo = {
        "tipo": "amostra dos preços marcados; causa por leitura do registro original, gravada no script",
        "populacao": {
            "origem": "parte 3 da medição 5: 30 códigos sorteados, primeira página de cada, só critério "
                      "confirmado como preço unitário, grupos de mesmo código e unidade com pelo menos "
                      f"{estatistica.MINIMO_PARA_REGRA} preços",
            "precos_avaliados_pela_regra": len(linhas),
            "itens_de_compra_distintos": len({linha["registro"]["idCompraItem"] for linha in linhas}),
            "marcados_com_1_5": marcados[1.5],
            "marcados_com_3": marcados[3.0],
            "marcados_so_com_1_5": marcados[1.5] - marcados[3.0],
        },
        "sorteio": {"por_multiplo": SORTEADOS_POR_MULTIPLO, "precos_distintos_lidos": len(tabela),
                    "nos_dois_sorteios": sum(1 for linha in tabela if len(linha["sorteado_em"]) == 2),
                    "registro_original_encontrado": sum(1 for linha in tabela if linha["registro_original_encontrado"]),
                    "por_modulo_do_registro_original": dict(Counter(linha.get("original_modulo") for linha in tabela)),
                    "situacao_no_registro_original": dict(Counter(linha.get("original_situacao") for linha in tabela)),
                    "preco_da_pesquisa_igual_ao_resultado_do_registro": sum(
                        1 for linha in tabela if linha.get("resultado_igual_ao_preco")),
                    "registro_sem_valor_de_resultado": sum(
                        1 for linha in tabela if linha.get("original_valor_unitario_resultado") is None)},
        "causas": {
            UNIDADE: "o preço é de outra unidade que a informada: caixa ou fardo registrado como a embalagem menor, "
                     "preço por peça ou grama numa unidade maior, ou lote inteiro com quantidade 1",
            DIGITACAO: "casas decimais ou zeros a mais ou a menos, ou o total no lugar do unitário com a quantidade mantida",
            ESPECIFICACAO: "o que foi comprado é outro produto ou serviço, visível na descrição, no objeto da compra "
                           "ou na marca",
            QUANTIDADE: "o preço acompanha uma quantidade muito diferente da usual",
            PRECO_REAL: "registro coerente e valor crível para o produto descrito; nada nele aponta erro ou outro produto",
            NAO_DEU: "registro coerente, mas valor difícil de crer para o produto descrito e sem indicação da causa, "
                     "ou registro que não permite escolher entre duas causas",
            "nao_comparavel": "preço que não se compara com o grupo: " + ", ".join(NAO_COMPARAVEL),
            "comparavel": "preço comparável que só está longe da mediana: " + ", ".join(COMPARAVEL),
        },
        "resumo": resumo,
        "tabela": tabela,
    }
    colunas = ["id_compra_item", "sorteado_em", "marcado_com_3", "causa", "evidencia", "codigo", "unidade",
               "data_da_compra", "uf", "preco_unitario", "quantidade", "grupo_n", "grupo_mediana",
               "razao_para_a_mediana", "original_unidade", "original_valor_unitario_estimado",
               "original_valor_unitario_resultado", "original_descricao", "link_pncp", "link_compras_gov_br"]

    def celula(linha: dict, coluna: str):
        valor = linha.get(coluna)
        if coluna == "sorteado_em":
            return " e ".join(valor)
        if isinstance(valor, bool):
            return "sim" if valor else "não"
        return valor

    celulas = [[celula(linha, coluna) for coluna in colunas] for linha in tabela]
    conferir_antes_de_publicar([conteudo, celulas], tabela, registros)
    gravar("m13_causas_de_valor_atipico", __doc__.splitlines()[0], m, conteudo)
    csv = gerar_csv(colunas, celulas)
    # Fim de linha LF, como o resto do repositório; trecho() já tirou as quebras de dentro do texto.
    (PASTA_RESULTADOS / "m13_causas_de_valor_atipico.csv").write_text(csv.replace("\r\n", "\n"), encoding="utf-8",
                                                                      newline="")


if __name__ == "__main__":
    main()
