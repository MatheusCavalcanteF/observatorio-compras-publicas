"""Medição 7: amostra aleatória de resultados de itens (Compras.gov.br, módulo de contratações).

Mesmo desenho da medição 3, com um dia sorteado por mês: consulta do total de páginas de
cada dia e PAGINAS páginas repartidas na proporção desse total. Valem as mesmas limitações
de amostra por conglomerado.

Mede as armadilhas de preço e de privacidade: vários fornecedores no mesmo item, resultados
cancelados, moeda estrangeira, valores simbólicos, tipo de pessoa do fornecedor, quanto a
regra de mascaramento por razão social concorda com a natureza jurídica informada e quantos
fornecedores têm natureza fora da tabela da Receita.

Rodar: python -m investigacao.m07_amostra_resultados
"""
from __future__ import annotations

from collections import Counter, defaultdict

from investigacao import estatistica, privacidade
from investigacao.amostra import SEMENTE, meses_entre, sortear_dias, sortear_paginas
from investigacao.comum import RESULTADOS, Medicao, gravar, proporcao
from investigacao.documento import cnpj_valido, normalizar_documento, tem_formato_de_cnpj, tem_formato_de_cpf
from investigacao.m03_amostra_itens import dias_entre

MESES = meses_entre("2025-11", "2026-10")
PAGINAS = 40
TAMANHO = 500
NATUREZA_EMPRESARIO_INDIVIDUAL = "2135"


def formato_do_documento(valor) -> str:
    """Descreve o formato do identificador do fornecedor sem guardar o identificador."""
    if valor is None or not str(valor).strip():
        return "vazio"
    normalizado = normalizar_documento(valor)
    if "*" in normalizado:
        return "mascarado na fonte"
    if tem_formato_de_cpf(normalizado):
        return "11 dígitos (formato de CPF)"
    if cnpj_valido(normalizado):
        return "CNPJ válido, só dígitos" if normalizado.isdigit() else "CNPJ válido, com letras"
    if tem_formato_de_cnpj(normalizado):
        return "formato de CNPJ, dígito verificador errado"
    return "outro"


def contar_fornecedores(linhas) -> dict:
    """Fornecedores distintos pelo CNPJ válido, numérico ou alfanumérico, e linhas sem CNPJ válido à parte.

    Linha com identificador vazio, mascarado, com caractere estranho, com outro tamanho ou com
    dígito verificador errado não vira fornecedor: não dá para saber se duas delas são o mesmo.
    Só os totais saem daqui, nunca o documento.
    """
    distintos, sem_cnpj = set(), 0
    for linha in linhas:
        cnpj = normalizar_documento(linha.get("niFornecedor"))
        if cnpj_valido(cnpj):
            distintos.add(cnpj)
        else:
            sem_cnpj += 1
    return {"distintos": len(distintos), "linhas_sem_cnpj_valido": sem_cnpj}


def e_individual(linha) -> bool:
    return privacidade.normalizar_natureza(linha.get("naturezaJuridicaId")) == NATUREZA_EMPRESARIO_INDIVIDUAL


def sem_natureza_juridica(linha) -> bool:
    """Mesma regra de ausência de `privacidade.normalizar_natureza`: None, vazio e só espaços."""
    return privacidade.normalizar_natureza(linha.get("naturezaJuridicaId")) is None


def coletar(m: Medicao):
    """Linhas da amostra, na ordem do sorteio, e o desenho: dias, total de páginas e de registros
    por dia e páginas sorteadas. A medição 15 usa as mesmas linhas, lidas só do cache."""
    dias = sortear_dias(MESES, 1, SEMENTE, "resultados")
    totais, registros_por_dia = {}, {}
    for dia in dias:
        # Nesta consulta a data final é inclusiva (medição 1): um dia é [dia, dia].
        primeira = m.json(RESULTADOS, {"dataResultadoPncpInicial": dia, "dataResultadoPncpFinal": dia,
                                       "pagina": 1, "tamanhoPagina": TAMANHO})
        totais[dia], registros_por_dia[dia] = int(primeira["totalPaginas"]), int(primeira["totalRegistros"])
    linhas = []
    sorteadas = sortear_paginas(totais, PAGINAS, SEMENTE, "resultados")
    for dia, pagina in sorteadas:
        corpo = m.json(RESULTADOS, {"dataResultadoPncpInicial": dia, "dataResultadoPncpFinal": dia,
                                    "pagina": pagina, "tamanhoPagina": TAMANHO})
        linhas += corpo["resultado"]
    return linhas, dias, totais, registros_por_dia, sorteadas


def main() -> None:
    m = Medicao()
    linhas, dias, totais, registros_por_dia, sorteadas = coletar(m)

    por_item = defaultdict(list)
    for linha in linhas:
        por_item[linha["idCompraItem"]].append(linha)
    chaves = Counter((linha["idCompraItem"], linha.get("sequencialResultado")) for linha in linhas)
    informados = [linha for linha in linhas if linha.get("situacaoCompraItemResultadoNome") == "Informado"]
    fornecedores_por_item = Counter(
        len({linha.get("niFornecedor") for linha in grupo if linha.get("situacaoCompraItemResultadoNome") == "Informado"})
        for grupo in por_item.values())

    # Concordância entre a regra por razão social e a natureza jurídica (só pessoa jurídica).
    juridicas = [linha for linha in linhas if linha.get("tipoPessoa") == "PJ"]
    individual = [linha for linha in juridicas if e_individual(linha)]

    def sem_natureza(linha) -> str:
        """A classe que o fornecedor receberia numa fonte que não informa a natureza jurídica."""
        return privacidade.classificar_fornecedor(linha.get("niFornecedor"), linha.get("nomeRazaoSocialFornecedor"))

    # Natureza fora da tabela da Receita mascara o fornecedor (decisão de 27/11/2026).
    fora_da_tabela = [linha for linha in juridicas if privacidade.natureza_fora_da_tabela(linha.get("naturezaJuridicaId"))]

    classes = {id(linha): sem_natureza(linha) for linha in juridicas}
    exibidos = [linha for linha in juridicas if classes[id(linha)] == privacidade.PESSOA_JURIDICA]
    individuais_exibidos = sum(1 for linha in exibidos if e_individual(linha))
    pelo_padrao = sum(1 for linha in individual if classes[id(linha)] == privacidade.MEI)
    nao_individuais = len(juridicas) - len(individual)
    atraso = sorted(dias for dias in (dias_entre(linha.get("dataResultadoPncp"), linha.get("dataInclusaoPncp"))
                                      for linha in linhas) if dias is not None)
    precos = [linha.get("valorUnitarioHomologado") for linha in informados]

    gravar("m07_amostra_resultados", __doc__.splitlines()[0], m, {
        "tipo": "amostra por conglomerado (dias e páginas)",
        "desenho": {"meses": MESES, "dias_por_mes": 1, "paginas_sorteadas": len(sorteadas),
                    "dias": [{"dia": dia, "resultados_no_dia": registros_por_dia[dia], "paginas_no_dia": totais[dia],
                              "paginas_sorteadas": sum(1 for d, _ in sorteadas if d == dia)} for dia in dias]},
        "linhas_na_amostra": len(linhas),
        "itens_distintos": len(por_item),
        "chaves_item_e_sequencial_repetidas": sum(1 for quantidade in chaves.values() if quantidade > 1),
        "por_situacao": dict(Counter(linha.get("situacaoCompraItemResultadoNome") for linha in linhas).most_common()),
        "itens_por_numero_de_fornecedores_informados": dict(sorted(fornecedores_por_item.items())),
        "itens_com_mais_de_um_fornecedor": proporcao(
            sum(quantidade for numero, quantidade in fornecedores_por_item.items() if numero > 1), len(por_item)),
        "por_tipo_de_pessoa": dict(Counter(linha.get("tipoPessoa") or "não informado" for linha in linhas).most_common()),
        "formato_do_documento_por_tipo_de_pessoa": {
            tipo: dict(Counter(formato_do_documento(linha.get("niFornecedor")) for linha in linhas
                               if (linha.get("tipoPessoa") or "não informado") == tipo).most_common())
            for tipo in sorted({linha.get("tipoPessoa") or "não informado" for linha in linhas})},
        "por_porte": dict(Counter(linha.get("porteFornecedorNome") or "não informado" for linha in linhas).most_common()),
        "mascaramento": {
            "linhas_de_pessoa_juridica": len(juridicas),
            "natureza_empresario_individual": len(individual),
            "parcela_empresario_individual": proporcao(len(individual), len(juridicas)),
            "sem_usar_a_natureza_juridica": {
                "linhas_que_a_regra_exibiria": len(exibidos),
                "empresarios_individuais_exibidos": individuais_exibidos,
                "parcela_dos_empresarios_individuais_exibida": proporcao(individuais_exibidos, len(individual)),
                "empresarios_individuais_pegos_pelo_numero_na_razao_social": proporcao(pelo_padrao, len(individual)),
                "parcela_das_demais_pessoas_juridicas_exibida": proporcao(
                    len(exibidos) - individuais_exibidos, nao_individuais),
            },
            "sem_natureza_juridica": sum(1 for linha in juridicas if sem_natureza_juridica(linha)),
            "natureza_fora_da_tabela": {
                "regra": "natureza informada pela fonte que não está na tabela da Receita lida em 26/11/2026 "
                         "(medição 14); o fornecedor fica mascarado",
                "linhas": len(fora_da_tabela),
                "fornecedores": contar_fornecedores(fora_da_tabela),
                "fornecedores_de_pessoa_juridica": contar_fornecedores(juridicas),
                "codigos": dict(Counter(privacidade.normalizar_natureza(linha.get("naturezaJuridicaId"))[:20]
                                        for linha in fora_da_tabela).most_common()),
            },
            "pessoa_fisica_mais_empresario_individual_sobre_o_total": proporcao(
                len(individual) + sum(1 for linha in linhas if linha.get("tipoPessoa") == "PF"), len(linhas)),
        },
        "precos_dos_resultados_informados": {
            "n": len(informados),
            "moeda_estrangeira": sum(1 for linha in informados if linha.get("moedaEstrangeiraId")),
            "valor_ausente_ou_zero": sum(1 for preco in precos if not preco),
            "valor_ate_um_centavo": sum(1 for preco in precos if preco and preco < 0.01),
            "com_percentual_de_desconto": sum(1 for linha in informados if linha.get("percentualDesconto")),
            "com_subcontratacao": sum(1 for linha in informados if linha.get("indicadorSubcontratacao")),
            "registro_de_precos_com_ordem_de_classificacao_acima_de_1": sum(
                1 for linha in informados if (linha.get("ordemClassificacaoSrp") or 0) > 1),
        },
        "dias_do_resultado_a_inclusao_no_pncp": {
            "n": len(atraso), "mediana": estatistica.quantil(atraso, 0.5), "q3": estatistica.quantil(atraso, 0.75),
            "p90": estatistica.quantil(atraso, 0.9), "p99": estatistica.quantil(atraso, 0.99),
            "negativos": sum(1 for dias in atraso if dias < 0),
        } if atraso else None,
    })


if __name__ == "__main__":
    main()
