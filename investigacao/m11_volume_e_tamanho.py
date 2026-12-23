"""Medição 11: quanto espaço os dados ocupam e se cabem em hospedagem estática.

Usa os registros de preço já guardados no cache (medição 5) para medir o tamanho por
registro em três formatos, com as colunas que o site usaria e o fornecedor já mascarado:

- Parquet com compressão zstd (arquivo de dados para download e para montar as páginas);
- JSON compactado com gzip (o que o navegador baixa na página de um item);
- JSON sem compressão (o que ocupa espaço no site publicado).

Depois projeta o total com a estimativa de registros da medição 6 e compara com os limites
de hospedagem lidos na documentação em 13/11/2026 (links no plano).

Limitações: os registros medidos vêm de 42 consultas (2 códigos inteiros, 30 códigos
sorteados e 10 PDMs escolhidos), não de uma amostra de todo o acervo; a projeção herda o
intervalo largo da medição 6.

Rodar: python -m investigacao.m11_volume_e_tamanho
"""
from __future__ import annotations

import gzip
import io
import json
import pyarrow as pa
import pyarrow.parquet as pq

from investigacao import privacidade
from investigacao.comum import PASTA_RESULTADOS, Medicao, gravar
from investigacao.m05_precos import CODIGOS_DA_PROVA, baixar_precos, classe_do_criterio, unidade_de

LIMITES = {
    "github_pages_site_publicado_bytes": 1_000_000_000,
    "github_pages_banda_mensal_bytes": 100_000_000_000,
    "github_repositorio_recomendado_bytes": 1_000_000_000,
    "github_arquivo_bloqueado_bytes": 100 * 1024 * 1024,
    "cloudflare_pages_arquivos_plano_gratuito": 20_000,
    "cloudflare_pages_arquivo_bytes": 25 * 1024 * 1024,
}


def linha_do_site(registro: dict) -> dict:
    fornecedor = privacidade.fornecedor_publico(registro.get("niFornecedor"), registro.get("nomeFornecedor"))
    return {
        "item": registro.get("idCompraItem"), "codigo": registro.get("codigoItemCatalogo"),
        "pdm": str(registro.get("codigoPdm") or ""), "classe": registro.get("codigoClasse"),
        "data": registro.get("dataCompra"), "preco": registro.get("precoUnitario"),
        "quantidade": registro.get("quantidade"), "unidade": unidade_de(registro),
        "uf": registro.get("estado"), "municipio": registro.get("codigoMunicipio"),
        "uasg": registro.get("codigoUasg"), "orgao": registro.get("codigoOrgao"),
        "esfera": registro.get("esfera"), "poder": registro.get("poder"),
        "marca": (registro.get("marca") or "").strip(), "criterio": classe_do_criterio(registro),
        "fornecedor_classe": fornecedor["classe"], "fornecedor_documento": fornecedor["documento"],
        "fornecedor_nome": fornecedor["nome"],
    }


def chave_do_registro(registro: dict) -> int:
    """Chave única de um registro da pesquisa de preços: idItemCompra (idCompraItem se repete)."""
    chave = registro.get("idItemCompra")
    if not isinstance(chave, int) or isinstance(chave, bool):
        raise ValueError("Registro de preço sem idItemCompra inteiro")
    return chave


def juntar_registros(lotes) -> dict[int, dict]:
    """Junta registros da pesquisa de preços pela chave única idItemCompra."""
    registros = {}
    for lote in lotes:
        for registro in lote:
            registros[chave_do_registro(registro)] = registro
    return registros


def main() -> None:
    m = Medicao()
    m05 = json.loads((PASTA_RESULTADOS / "m05_precos.json").read_text(encoding="utf-8"))
    m06 = json.loads((PASTA_RESULTADOS / "m06_volume_da_pesquisa_de_precos.json").read_text(encoding="utf-8"))
    m01 = json.loads((PASTA_RESULTADOS / "m01_datas_e_limites.json").read_text(encoding="utf-8"))

    lotes = [baixar_precos(m, codigo) for codigo in CODIGOS_DA_PROVA]
    lotes += [baixar_precos(m, linha["codigo"], paginas=1) for linha in m05["codigos_sorteados"]["codigos"]]
    lotes += [baixar_precos(m, linha["pdm"], paginas=1, tipo="codigoPdm")
              for linha in m05["materiais_variados_por_pdm"] if linha.get("pdm")]
    consultas = len(lotes)
    registros = juntar_registros(lotes)
    linhas = [linha_do_site(registro) for _, registro in sorted(
        registros.items(),
        key=lambda par: (par[1].get("codigoItemCatalogo") or 0, par[1].get("dataCompra") or "",
                         par[1].get("idCompraItem") or "", par[0]))]

    memoria = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(linhas), memoria, compression="zstd", compression_level=9)
    bytes_parquet = memoria.getbuffer().nbytes

    por_codigo = {}
    for linha in linhas:
        por_codigo.setdefault(linha["codigo"], []).append(linha)
    json_bruto = json_gzip = 0
    maiores = []
    for codigo, grupo in por_codigo.items():
        texto = json.dumps(grupo, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        json_bruto += len(texto)
        json_gzip += len(gzip.compress(texto, 9, mtime=0))
        maiores.append(len(texto))
    n = len(linhas)
    por_registro = {"parquet_zstd": round(bytes_parquet / n, 1), "json": round(json_bruto / n, 1),
                    "json_gzip": round(json_gzip / n, 1)}

    estimativa = m06["estimativa_para_todos_os_pdms_ativos"]

    def projetar(registros_totais: int) -> dict:
        return {"registros": registros_totais,
                "parquet_zstd_megabytes": round(registros_totais * por_registro["parquet_zstd"] / 1e6),
                "json_megabytes": round(registros_totais * por_registro["json"] / 1e6),
                "json_gzip_megabytes": round(registros_totais * por_registro["json_gzip"] / 1e6)}

    anos = {mes_m01["mes"][:4] for mes_m01 in m01["por_mes"] if mes_m01["itens"]}
    linhas_por_ano = {ano: sum(mes_m01["itens"] for mes_m01 in m01["por_mes"] if mes_m01["mes"].startswith(ano))
                      for ano in sorted(anos)}
    resultados_por_ano = {ano: sum(mes_m01["resultados"] for mes_m01 in m01["por_mes"] if mes_m01["mes"].startswith(ano))
                          for ano in sorted(anos)}
    centro = projetar(estimativa["registros"])

    gravar("m11_volume_e_tamanho", __doc__.splitlines()[0], m, {
        "tipo": "tamanho medido em registros do cache; totais projetados a partir da estimativa da medição 6",
        "registros_medidos": n, "consultas_de_origem": consultas, "codigos_distintos": len(por_codigo),
        "bytes_por_registro": por_registro,
        "maior_json_de_um_codigo_bytes": max(maiores),
        "modulo_de_contratacoes_linhas_por_ano_de_inclusao": linhas_por_ano,
        "modulo_de_contratacoes_resultados_por_ano": resultados_por_ano,
        "projecao_pesquisa_de_precos": {
            "estimativa_central": centro,
            "limite_inferior_ic95": projetar(estimativa["ic95"][0]),
            "limite_superior_ic95": projetar(estimativa["ic95"][1]),
        },
        "limites_de_hospedagem": LIMITES,
        "comparacao": {
            "json_de_todos_os_registros_cabe_em_1_gb": centro["json_megabytes"] * 1e6 < LIMITES["github_pages_site_publicado_bytes"],
            "json_no_limite_superior_cabe_em_1_gb": projetar(estimativa["ic95"][1])["json_megabytes"] * 1e6
            < LIMITES["github_pages_site_publicado_bytes"],
            "parquet_de_todos_os_registros_cabe_em_1_gb": centro["parquet_zstd_megabytes"] * 1e6
            < LIMITES["github_pages_site_publicado_bytes"],
            "parquet_no_limite_superior_cabe_em_1_gb": projetar(estimativa["ic95"][1])["parquet_zstd_megabytes"] * 1e6
            < LIMITES["github_pages_site_publicado_bytes"],
            "um_arquivo_por_pdm_ativo_cabe_em_20_mil_arquivos": m06["catalogo"]["pdms_ativos"]
            < LIMITES["cloudflare_pages_arquivos_plano_gratuito"],
            "pdms_ativos": m06["catalogo"]["pdms_ativos"],
        },
    })


if __name__ == "__main__":
    main()
