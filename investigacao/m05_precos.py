"""Medição 5: pesquisa de preços do Compras.gov.br, por código de catálogo.

Partes:
1. os dois códigos da prova de conceito (462824 e 619112), baixados inteiros;
2. dez materiais variados, escolhidos pelo nome do padrão descritivo (PDM) no catálogo,
   para testar a ferramenta pública de preços. A regra de escolha é fixa: o PDM ativo cujo
   nome é igual ao termo ou, se não houver, o de nome mais curto que começa com o termo;
3. CODIGOS_SORTEADOS códigos sorteados entre os que apareceram com preço na amostra de
   itens (medição 3), para medir unidades e dispersão sem escolher os casos a dedo.

Para cada código: registros, unidades, quartis por unidade, regra de valor atípico,
campos vazios, critério de julgamento e classes de fornecedor. Só entram nos quartis e na
regra, como no site, as compras com critério confirmado como preço unitário. As julgadas por
maior desconto e as de critério não confirmado são contadas à parte, e o resultado mostra
como ficariam as contas se as de critério não confirmado entrassem.

Limitação: nas partes 2 e 3 só entra a primeira página (até 500 registros, os que a API
devolve primeiro). Na parte 2 a consulta é por PDM, que reúne vários códigos de item. O total de registros de cada código é contagem; as estatísticas dessas
partes são de até 500 registros e não de todos.

Rodar: python -m investigacao.m05_precos
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from decimal import Decimal

from investigacao import estatistica, privacidade, texto
from investigacao.amostra import SEMENTE, gerador
from investigacao.comum import PASTA_DADOS, PRECO_MATERIAL, Medicao, baixar_pdms, gravar, proporcao

CODIGOS_DA_PROVA = (462824, 619112)
CODIGOS_SORTEADOS = 30
TERMOS = ["PNEU VEICULO AUTOMOTIVO", "GASOLINA", "OLEO DIESEL", "PAPEL RECICLADO", "ARROZ BENEFICIADO",
          "LEITE EM PO", "MICROCOMPUTADOR", "CIMENTO PORTLAND", "DIPIRONA SODICA", "AGUA MINERAL NATURAL"]
FATOR_LARGO = 3.0  # alternativa mais conservadora à regra padrão, medida para comparação

# Valores de criterioJulgamento na pesquisa de preços. A fonte mistura letras do sistema antigo com
# números do PNCP. O significado sai do cruzamento com a amostra do módulo de contratações (medição 3),
# que traz o nome do critério; o resultado guarda a tabela. "V" e "1" aparecem como menor preço, "D"
# como maior desconto e "0" como "não se aplica". "2" é o número de maior desconto no PNCP. Só a lista
# de preço unitário entra nas estatísticas; o resto fica fora mesmo se o significado estiver errado.
CRITERIOS_DE_PRECO_UNITARIO = frozenset({"V", "1"})
CRITERIOS_DE_MAIOR_DESCONTO = frozenset({"D", "2"})
CRITERIOS_NAO_CONFIRMADOS = frozenset({"", "0"})  # vazio e "0": não se sabe se o preço é unitário
CRITERIOS_CONHECIDOS = CRITERIOS_DE_PRECO_UNITARIO | CRITERIOS_DE_MAIOR_DESCONTO | CRITERIOS_NAO_CONFIRMADOS
ORDEM_DOS_CRITERIOS = ("V", "1", "D", "2", "0", "")
PRECO_UNITARIO = "preço unitário"
MAIOR_DESCONTO = "maior desconto"
NAO_CONFIRMADO = "critério não confirmado"


class CriterioDesconhecido(ValueError):
    """criterioJulgamento fora da lista conhecida: a fonte mudou e a classificação precisa ser revista."""


def baixar_precos(m: Medicao, codigo: int, paginas: int | None = None, tipo: str = "codigoItemCatalogo") -> list[dict]:
    """Registros de preço de um código de item (ou de um PDM). Sem `paginas`, baixa tudo."""
    registros, pagina = [], 1
    while True:
        corpo = m.json(PRECO_MATERIAL, {"tipo": tipo, "codigo": codigo,
                                        "pagina": pagina, "tamanhoPagina": 500})
        registros += corpo["resultado"]
        if pagina >= corpo["totalPaginas"] or (paginas and pagina >= paginas):
            return registros
        pagina += 1


def total_de(m: Medicao, codigo: int, tipo: str = "codigoItemCatalogo") -> int:
    return int(m.json(PRECO_MATERIAL, {"tipo": tipo, "codigo": codigo,
                                       "pagina": 1, "tamanhoPagina": 500})["totalRegistros"])


def _capacidade_por_extenso(capacidade: float) -> str:
    """A capacidade com todos os algarismos, sem potência de dez nem zero sobrando: 10, 0.5, 1234567."""
    texto_da_capacidade = f"{Decimal(repr(float(capacidade))):f}"
    return texto_da_capacidade.rstrip("0").rstrip(".") if "." in texto_da_capacidade else texto_da_capacidade


def unidade_de(registro: dict) -> str:
    """Unidade de fornecimento: sigla, capacidade e unidade de medida. Sem a medida, a capacidade maior que 1 continua no nome
    ("CX 50"), para que caixas de tamanhos diferentes não fiquem no mesmo grupo."""
    sigla = texto.normalizar_unidade(registro.get("siglaUnidadeFornecimento"))
    capacidade = registro.get("capacidadeUnidadeFornecimento") or 0
    medida = texto.normalizar_unidade(registro.get("siglaUnidadeMedida"))
    if capacidade and medida:
        return f"{sigla} {_capacidade_por_extenso(capacidade)} {medida}"
    if capacidade > 1 and sigla:
        return f"{sigla} {_capacidade_por_extenso(capacidade)}"
    return " ".join(parte for parte in (sigla, medida) if parte) or "SEM UNIDADE"


def classe_do_fornecedor(registro: dict) -> str:
    return privacidade.classificar_fornecedor(registro.get("niFornecedor"), registro.get("nomeFornecedor"))


def codigo_do_criterio(registro: dict) -> str:
    """Valor de criterioJulgamento sem espaços. Valor fora da lista conhecida interrompe a execução."""
    valor = registro.get("criterioJulgamento")
    codigo = valor.strip() if isinstance(valor, str) else None
    if codigo not in CRITERIOS_CONHECIDOS:
        raise CriterioDesconhecido(
            f"criterioJulgamento {valor!r} no item {registro.get('idCompraItem')!r} não está na lista conhecida "
            "(preço unitário: V, 1; maior desconto: D, 2; não confirmado: vazio, 0). Confira na fonte o que ele "
            "significa e atualize as listas em investigacao/m05_precos.py antes de seguir.")
    return codigo


def classe_do_criterio(registro: dict) -> str:
    """Preço unitário, maior desconto ou critério não confirmado. Vazio e "0" são sempre não confirmados,
    mesmo com percentual de desconto. Em "V" e "1", percentual acima de zero vale como maior desconto."""
    codigo = codigo_do_criterio(registro)
    if codigo in CRITERIOS_NAO_CONFIRMADOS:
        return NAO_CONFIRMADO
    if codigo in CRITERIOS_DE_MAIOR_DESCONTO or (registro.get("percentualMaiorDesconto") or 0) > 0:
        return MAIOR_DESCONTO
    return PRECO_UNITARIO


def contagem_por_criterio(registros: list[dict]) -> dict:
    contagem = Counter(codigo_do_criterio(registro) for registro in registros)
    return {codigo or "vazio": contagem[codigo] for codigo in ORDEM_DOS_CRITERIOS}


def cruzar_com_a_amostra(registros: list[dict], criterio_por_compra: dict[str, set]) -> dict:
    """Código do critério na pesquisa de preços contra o nome do critério na amostra de itens."""
    pares = Counter()
    for registro in registros:
        nomes = criterio_por_compra.get(str(registro.get("idCompra")))
        if nomes:
            pares[f"{codigo_do_criterio(registro) or 'vazio'} -> {' ou '.join(sorted(nomes))}"] += 1
    return dict(sorted(pares.items(), key=lambda par: (-par[1], par[0])))


def grupos_por_unidade(registros: list[dict]) -> dict[str, list]:
    grupos = defaultdict(list)
    for registro in registros:
        grupos[unidade_de(registro)].append(registro.get("precoUnitario"))
    return grupos


def estatisticas(grupos: dict[str, list]) -> dict:
    """Quartis por unidade e regra de valor atípico, do maior grupo para o menor."""
    unidades = []
    atipicos = atipicos_largo = avaliados = 0
    for unidade, precos in sorted(grupos.items(), key=lambda par: -len(par[1])):
        resumo = estatistica.resumo(precos)
        limites = estatistica.limites_de_valor_atipico(precos)
        fora = sum(1 for preco in precos if estatistica.e_valor_atipico(preco, limites))
        if limites:
            atipicos += fora
            avaliados += resumo["n"]
            largos = estatistica.limites_de_valor_atipico(precos, FATOR_LARGO)
            atipicos_largo += sum(1 for preco in precos if estatistica.e_valor_atipico(preco, largos))
        unidades.append({"unidade": unidade, **{chave: (round(valor, 4) if isinstance(valor, float) else valor)
                                                for chave, valor in resumo.items()},
                         "valores_atipicos": fora if limites else None})
    return {"unidades": unidades, "precos_avaliados_pela_regra": avaliados, "valores_atipicos": atipicos,
            "valores_atipicos_com_fator_3": atipicos_largo}


def razoes_dos_maiores_grupos(grupos: list[dict]) -> dict:
    """As razões de todos os grupos. A que não cabe num float é None e conta como a maior."""
    def ponto(razoes: list, fracao: float, casas: int) -> float | None:
        return estatistica.arredondar(estatistica.quantil(razoes, fracao), casas)

    razoes = estatistica.em_ordem([grupo["razao_max_min"] for grupo in grupos])
    razoes_quartis = estatistica.em_ordem([grupo["razao_q3_q1"] for grupo in grupos])
    return {
        "razao_max_min_no_maior_grupo": {"mediana": ponto(razoes, 0.5, 1), "q3": ponto(razoes, 0.75, 1),
                                         "maxima": estatistica.arredondar(razoes[-1], 1)} if razoes else None,
        "razao_q3_q1_no_maior_grupo": {"mediana": ponto(razoes_quartis, 0.5, 2),
                                       "q3": ponto(razoes_quartis, 0.75, 2)} if razoes_quartis else None}


def descrever(registros: list[dict]) -> dict:
    """Resumo de um código, sem nenhum dado de fornecedor.

    Como no site, só compras com critério confirmado como preço unitário entram nos grupos e na regra
    de valor atípico. As julgadas por maior desconto ficam fora porque o campo pode trazer um valor que
    não é unitário, e são contadas com quantas cairiam fora da faixa da regra. As de critério não
    confirmado ficam fora porque não se sabe se o preço é unitário; o resumo mostra como ficariam as
    contas com elas dentro. As contagens que descrevem a fonte (registros, unidades, campos vazios)
    incluem todos os registros.
    """
    classes = [classe_do_criterio(registro) for registro in registros]  # o contrato é conferido antes das contas
    unitarios = [registro for registro, classe in zip(registros, classes) if classe == PRECO_UNITARIO]
    com_desconto = [registro for registro, classe in zip(registros, classes) if classe == MAIOR_DESCONTO]
    nao_confirmados = [registro for registro, classe in zip(registros, classes) if classe == NAO_CONFIRMADO]
    grupos = grupos_por_unidade(unitarios)
    contas = estatisticas(grupos)
    limites_por_unidade = {unidade: estatistica.limites_de_valor_atipico(precos) for unidade, precos in grupos.items()}
    atipicos_com_desconto = sum(1 for registro in com_desconto if estatistica.e_valor_atipico(
        registro.get("precoUnitario"), limites_por_unidade.get(unidade_de(registro))))
    precos_com_desconto = [registro["precoUnitario"] for registro in com_desconto if registro.get("precoUnitario")]
    com_nao_confirmados = estatisticas(grupos_por_unidade(unitarios + nao_confirmados))
    maior = com_nao_confirmados["unidades"][0] if com_nao_confirmados["unidades"] else None
    chaves = Counter(registro.get("idCompraItem") for registro in registros)
    datas = sorted(registro["dataCompra"] for registro in registros if registro.get("dataCompra"))
    return {
        "registros_analisados": len(registros),
        "itens_de_compra_distintos": len(chaves),
        "itens_com_mais_de_um_registro": sum(1 for quantidade in chaves.values() if quantidade > 1),
        "data_da_compra_mais_antiga": datas[0] if datas else None,
        "data_da_compra_mais_recente": datas[-1] if datas else None,
        "unidades_distintas": len({unidade_de(registro) for registro in registros}),
        "unidades": contas["unidades"][:20],
        "precos_avaliados_pela_regra": contas["precos_avaliados_pela_regra"],
        "valores_atipicos": contas["valores_atipicos"],
        "valores_atipicos_com_fator_3": contas["valores_atipicos_com_fator_3"],
        "sem_preco_ou_preco_zero": sum(1 for registro in registros if not registro.get("precoUnitario")),
        "capacidade_zero_ou_ausente": sum(1 for registro in registros if not registro.get("capacidadeUnidadeFornecimento")),
        "sem_marca": sum(1 for registro in registros if not (registro.get("marca") or "").strip()),
        "sem_fornecedor": sum(1 for registro in registros if not registro.get("niFornecedor")),
        "por_criterio_de_julgamento": contagem_por_criterio(registros),
        "julgados_por_maior_desconto": len(com_desconto),
        "maior_desconto_fora_da_faixa_dos_demais": atipicos_com_desconto,
        "maior_desconto_maior_preco_unitario": max(precos_com_desconto) if precos_com_desconto else None,
        "criterio_nao_confirmado": len(nao_confirmados),
        "se_incluir_criterio_nao_confirmado": {
            "precos_avaliados_pela_regra": com_nao_confirmados["precos_avaliados_pela_regra"],
            "valores_atipicos": com_nao_confirmados["valores_atipicos"],
            "valores_atipicos_com_fator_3": com_nao_confirmados["valores_atipicos_com_fator_3"],
            "maior_grupo": {chave: maior[chave] for chave in ("unidade", "n", "q1", "mediana", "q3")} if maior else None,
        },
        "por_esfera": dict(Counter(registro.get("esfera") or "sem esfera" for registro in registros).most_common()),
        "ufs": len({registro.get("estado") for registro in registros if registro.get("estado")}),
        "fornecedor_por_classe": dict(Counter(classe_do_fornecedor(registro) for registro in registros).most_common()),
        "bytes_json_por_registro": round(sum(len(json.dumps(registro, ensure_ascii=False).encode("utf-8"))
                                             for registro in registros) / max(len(registros), 1)),
    }


def escolher_pdm(pdms: list[dict], termo: str) -> dict | None:
    """PDM ativo de nome igual ao termo; sem igual, o de nome mais curto que começa com o termo."""
    candidatos = []
    for pdm in pdms:
        nome = texto.normalizar_unidade(pdm.get("nomePdm"))
        if pdm.get("statusPdm") and (nome == termo or nome.startswith(termo + " ")):
            candidatos.append((nome != termo, len(nome), nome, pdm))
    if not candidatos:
        return None
    pdm = min(candidatos, key=lambda candidato: candidato[:3])[3]
    return {"termo": termo, "pdm": pdm["codigoPdm"], "nome_do_pdm": pdm["nomePdm"].strip(),
            "classe": pdm.get("nomeClasse"), "pdms_que_casam_com_o_termo": len(candidatos)}


def main() -> None:
    m = Medicao()

    lidos = {}  # todos os registros lidos, por item de compra, para a contagem geral por critério
    prova = []
    for codigo in CODIGOS_DA_PROVA:
        registros = baixar_precos(m, codigo)
        lidos.update((registro.get("idCompraItem"), registro) for registro in registros)
        prova.append({"codigo": codigo, "total_de_registros": total_de(m, codigo),
                      "descricao": (registros[0].get("descricaoItem") or "").strip() if registros else None,
                      **descrever(registros)})

    pdms = baixar_pdms(m)
    variados = []
    for termo in TERMOS:
        escolhido = escolher_pdm(pdms, termo)
        if escolhido is None:
            variados.append({"termo": termo, "pdm": None})
            continue
        registros = baixar_precos(m, escolhido["pdm"], paginas=1, tipo="codigoPdm")
        lidos.update((registro.get("idCompraItem"), registro) for registro in registros)
        variados.append({**escolhido, "total_de_registros": total_de(m, escolhido["pdm"], "codigoPdm"),
                         "codigos_de_item_distintos": len({registro.get("codigoItemCatalogo") for registro in registros}),
                         **descrever(registros)})

    # Códigos sorteados entre os que tiveram preço na amostra de itens.
    extrato = PASTA_DADOS / "derivado" / "amostra_itens.jsonl"
    candidatos = sorted({json.loads(linha)["codigo"] for linha in extrato.open(encoding="utf-8")
                         if '"tem_codigo": true' in linha and '"tem_resultado": true' in linha})
    criterio_por_compra = defaultdict(set)
    for linha in extrato.open(encoding="utf-8"):
        item = json.loads(linha)
        criterio_por_compra[item["compra"]].add(item["criterio"])
    sorteados = sorted(gerador(SEMENTE, "codigos").sample(candidatos, CODIGOS_SORTEADOS))
    aleatorios = []
    for codigo in sorteados:
        registros = baixar_precos(m, codigo, paginas=1)
        lidos.update((registro.get("idCompraItem"), registro) for registro in registros)
        resumo = descrever(registros)
        aleatorios.append({"codigo": codigo, "total_de_registros": total_de(m, codigo), **resumo})

    def maior_grupo(linha):
        return linha["unidades"][0] if linha.get("unidades") else None

    grupos_grandes = [maior_grupo(linha) for linha in aleatorios
                      if maior_grupo(linha) and maior_grupo(linha)["n"] >= estatistica.MINIMO_PARA_REGRA]
    totais = sorted(linha["total_de_registros"] for linha in aleatorios)
    avaliados = sum(linha["precos_avaliados_pela_regra"] for linha in aleatorios)
    incluindo = [linha["se_incluir_criterio_nao_confirmado"] for linha in aleatorios]
    avaliados_incluindo = sum(linha["precos_avaliados_pela_regra"] for linha in incluindo)
    classes_lidas = Counter(classe_do_criterio(registro) for registro in lidos.values())

    gravar("m05_precos", __doc__.splitlines()[0], m, {
        "tipo": "contagem total por código; estatísticas das partes 2 e 3 são de até 500 registros por código",
        "regra_de_valor_atipico": f"logaritmo do preço fora de Q1 - {estatistica.FATOR} AIQ ou Q3 + {estatistica.FATOR} AIQ, "
                                  f"em grupos de mesmo código e unidade com pelo menos {estatistica.MINIMO_PARA_REGRA} preços, "
                                  "só com as compras de critério confirmado como preço unitário",
        "criterio_de_julgamento": {
            "itens_de_compra_lidos": len(lidos),
            "por_codigo": contagem_por_criterio(list(lidos.values())),
            "por_classe": {classe: classes_lidas[classe] for classe in (PRECO_UNITARIO, MAIOR_DESCONTO, NAO_CONFIRMADO)},
            "classificacao": "preço unitário: V, 1 sem percentual de desconto; maior desconto: D, 2, ou V e 1 "
                             "com percentual acima de zero; não confirmado: vazio, 0, com ou sem percentual. "
                             "Valor fora da lista interrompe a medição",
            "conferencia_com_a_amostra_de_itens": {
                "como": "registros cuja compra está na amostra do módulo de contratações (medição 3), "
                        "pelo código na pesquisa de preços e o nome do critério na amostra",
                "pares": cruzar_com_a_amostra(list(lidos.values()), criterio_por_compra),
            },
        },
        "codigos_da_prova": prova,
        "materiais_variados_por_pdm": variados,
        "codigos_sorteados": {
            "candidatos": len(candidatos),
            "sorteados": len(sorteados),
            "sem_nenhum_registro_de_preco": sum(1 for linha in aleatorios if linha["total_de_registros"] == 0),
            "registros_por_codigo": {"minimo": totais[0], "mediana": estatistica.quantil(totais, 0.5),
                                     "q3": estatistica.quantil(totais, 0.75), "maximo": totais[-1]},
            "com_mais_de_uma_unidade": sum(1 for linha in aleatorios if linha["unidades_distintas"] > 1),
            "grupos_com_pelo_menos_20_precos": len(grupos_grandes),
            **razoes_dos_maiores_grupos(grupos_grandes),
            "parcela_de_valores_atipicos": proporcao(sum(linha["valores_atipicos"] for linha in aleatorios), avaliados),
            "parcela_de_valores_atipicos_com_fator_3": proporcao(
                sum(linha["valores_atipicos_com_fator_3"] for linha in aleatorios), avaliados),
            "precos_avaliados_pela_regra": avaliados,
            "se_incluir_criterio_nao_confirmado": {
                "precos_avaliados_pela_regra": avaliados_incluindo,
                "parcela_de_valores_atipicos": proporcao(sum(linha["valores_atipicos"] for linha in incluindo),
                                                         avaliados_incluindo),
                "parcela_de_valores_atipicos_com_fator_3": proporcao(
                    sum(linha["valores_atipicos_com_fator_3"] for linha in incluindo), avaliados_incluindo),
            },
            "codigos": [{chave: linha[chave] for chave in ("codigo", "total_de_registros", "registros_analisados",
                                                           "unidades_distintas", "valores_atipicos")}
                        | {"maior_grupo": maior_grupo(linha)} for linha in aleatorios],
        },
    })


if __name__ == "__main__":
    main()
