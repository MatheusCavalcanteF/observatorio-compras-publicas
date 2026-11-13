"""Medição 2: cadastro de unidades compradoras (UASG) e órgãos do Compras.gov.br.

Os itens de compra não trazem a esfera (federal, estadual, municipal). Ela vem do cadastro:
item -> UASG -> órgão -> esfera. Este script baixa os dois cadastros inteiros e grava o
mapa de UASG para esfera em dados/, fora do Git, para as outras medições.

Rodar: python -m investigacao.m02_cadastro_orgaos
"""
from __future__ import annotations

import json
from collections import Counter

from investigacao.comum import ORGAO, PASTA_DADOS, UASG, Medicao, gravar

MAPA = PASTA_DADOS / "derivado" / "uasg_esfera.json"
ESFERAS = {"F": "federal", "E": "estadual", "M": "municipal", "D": "distrital"}


def baixar_tudo(m: Medicao, base: str, filtro: dict) -> list[dict]:
    registros, pagina = [], 1
    while True:
        corpo = m.json(base, {**filtro, "pagina": pagina})
        registros += corpo["resultado"]
        if pagina >= corpo["totalPaginas"]:
            return registros
        pagina += 1


def carregar_mapa() -> dict:
    return json.loads(MAPA.read_text(encoding="utf-8"))


def main() -> None:
    m = Medicao()
    orgaos = baixar_tudo(m, ORGAO, {"statusOrgao": "true"}) + baixar_tudo(m, ORGAO, {"statusOrgao": "false"})
    uasgs = baixar_tudo(m, UASG, {"statusUasg": "true"}) + baixar_tudo(m, UASG, {"statusUasg": "false"})

    esfera_do_orgao = {orgao["codigoOrgao"]: orgao.get("esfera") for orgao in orgaos}
    poder_do_orgao = {orgao["codigoOrgao"]: orgao.get("poder") for orgao in orgaos}
    mapa = {}
    for uasg in uasgs:
        codigo = str(uasg["codigoUasg"]).strip()
        mapa[codigo] = {"esfera": esfera_do_orgao.get(uasg.get("codigoOrgao")),
                        "poder": poder_do_orgao.get(uasg.get("codigoOrgao")),
                        "uf": uasg.get("siglaUf"), "municipio_ibge": uasg.get("codigoMunicipioIbge"),
                        "orgao": uasg.get("codigoOrgao"), "ativa": bool(uasg.get("statusUasg"))}
    MAPA.parent.mkdir(parents=True, exist_ok=True)
    MAPA.write_text(json.dumps(mapa, ensure_ascii=False), encoding="utf-8")

    def por_esfera(linhas):
        contagem = Counter(ESFERAS.get(linha["esfera"], "sem esfera no cadastro") for linha in linhas)
        return dict(sorted(contagem.items()))

    ativas = [linha for linha in mapa.values() if linha["ativa"]]
    gravar("m02_cadastro_orgaos", __doc__.splitlines()[0], m, {
        "tipo": "contagem total dos cadastros",
        "orgaos": len(orgaos),
        "orgaos_ativos": sum(1 for orgao in orgaos if orgao.get("statusOrgao")),
        "uasgs": len(uasgs),
        "uasgs_codigos_distintos": len(mapa),
        "uasgs_ativas": len(ativas),
        "uasgs_por_esfera": por_esfera(mapa.values()),
        "uasgs_ativas_por_esfera": por_esfera(ativas),
        "uasgs_ativas_municipais_municipios_distintos": len(
            {linha["municipio_ibge"] for linha in ativas if linha["esfera"] == "M" and linha["municipio_ibge"]}),
    })


if __name__ == "__main__":
    main()
