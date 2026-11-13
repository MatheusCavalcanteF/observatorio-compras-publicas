"""Medição 10: sondagem de acesso às outras fontes avaliadas.

Para cada endereço, uma requisição com o User-Agent do projeto. O resultado registra o que
voltou: status, tipo de conteúdo, tamanho, tempo, título da página e trechos que casam com
os padrões procurados (licença, datas, nomes de arquivos). Não baixa as bases.

Isto mede se o endereço responde a um programa, sem conta e sem chave. Licença, frequência
e cobertura de cada fonte foram lidas nas páginas e estão no plano, com o link.

Um redirecionamento para domínio fora do catálogo é recusado pelo cliente e fica registrado
como tal, sem seguir.

Rodar: python -m investigacao.m10_outras_fontes
"""
from __future__ import annotations

import re

from investigacao.coleta import ErroDeColeta
from investigacao.comum import Medicao, gravar

GOV = "https://www.gov.br"
SONDAS = [
    ("IPCA, número-índice (IBGE, agregado 1737, variável 2266)",
     "https://servicodados.ibge.gov.br/api/v3/agregados/1737/periodos/-3/variaveis/2266?localidades=N1[all]",
     [r'"\d{6}":"[\d.]+"']),
    ("IPCA, metadados do agregado 1737 (IBGE)", "https://servicodados.ibge.gov.br/api/v3/agregados/1737/metadados",
     [r'"periodicidade":\{[^}]*\}', r'"pesquisa":"[^"]*"']),
    ("ANP, série histórica de preços de combustíveis",
     GOV + "/anp/pt-br/assuntos/precos-e-defesa-da-concorrencia/precos/precos-revenda-e-de-distribuicao-combustiveis/"
     "serie-historica-do-levantamento-de-precos", [r"semanal[^<]{0,60}", r"mensal[^<]{0,60}", r"[\w-]+\.xlsx"]),
    ("CMED, listas de preços de medicamentos (Anvisa)", GOV + "/anvisa/pt-br/assuntos/medicamentos/cmed/precos",
     [r"Publicada em \d{2}/\d{2}/\d{4}[^<]{0,40}", r"[\w-]+\.xlsx?"]),
    ("Banco de Preços em Saúde, bases anuais (Ministério da Saúde)",
     GOV + "/saude/pt-br/acesso-a-informacao/banco-de-precos/bases-anuais-compiladas", [r"Ano[- ]base[^<]{0,30}", r"20\d\d\.csv"]),
    ("SINAPI (Caixa)", "https://www.caixa.gov.br/poder-publico/modernizacao-gestao/sinapi/Paginas/default.aspx",
     [r"SINAPI[^<]{0,80}"]),
    ("FIPE, índice de preços de veículos", "https://www.fipe.org.br/pt-br/indices/veiculos/", [r"[Tt]ermos? de [Uu]so[^<]{0,60}"]),
    ("CNPJ, dados abertos (Receita Federal)", "https://arquivos.receitafederal.gov.br/dados/cnpj/dados_abertos_cnpj/",
     [r"20\d\d-\d\d/"]),
    ("CEIS, página de download (Portal da Transparência)", "https://portaldatransparencia.gov.br/download-de-dados/ceis",
     [r'"ano"\s*:\s*"\d{4}"[^}]{0,60}', r"Atualiza[^<]{0,80}"]),
    ("CNEP, página de download (Portal da Transparência)", "https://portaldatransparencia.gov.br/download-de-dados/cnep",
     [r'"ano"\s*:\s*"\d{4}"[^}]{0,60}']),
    ("CEIS pela API, sem chave (Portal da Transparência)", "https://api.portaldatransparencia.gov.br/api-de-dados/ceis?pagina=1", []),
    ("TCE-SP, API de municípios", "https://transparencia.tce.sp.gov.br/api/json/municipios", [r'"municipio":"[^"]+"']),
    ("TCE-RS, dados abertos", "https://dados.tce.rs.gov.br/", [r"licita[^<]{0,60}"]),
    ("TCU, dados abertos", "https://portal.tcu.gov.br/dados-abertos", []),
    ("Querido Diário, API de diários", "https://api.queridodiario.ok.org.br/gazettes?querystring=licitacao&size=1",
     [r'"total_gazettes":\d+', r'"date":"[\d-]+"']),
    ("Querido Diário, API de cidades", "https://api.queridodiario.ok.org.br/cities?levels=3", [r'"level":"\d"']),
    ("Compras.gov.br, página pública de uma compra (o link usado na prova de conceito)",
     "https://cnetmobile.estaleiro.serpro.gov.br/comprasnet-web/public/compras/acompanhamento-compra?compra=16016505000072026",
     [r"<app-root", r"<title>[^<]*</title>"]),
]


def main() -> None:
    m = Medicao()
    linhas = []
    for nome, endereco, padroes in SONDAS:
        linha = {"fonte": nome, "endereco": endereco}
        try:
            resposta = m.obter(endereco)
        except ErroDeColeta as erro:
            linhas.append({**linha, "status": None, "erro": type(erro).__name__, "detalhe": str(erro)[:200]})
            continue
        corpo = resposta.texto()
        titulo = re.search(r"<title[^>]*>([^<]{0,120})", corpo)
        achados = {}
        for padrao in padroes:
            casos = sorted(set(re.findall(padrao, corpo)))
            achados[padrao] = {"ocorrencias": len(casos), "exemplos": [caso[:120] for caso in casos[:4] + casos[-2:]]}
        linhas.append({**linha, "status": resposta.status, "endereco_final": resposta.url if resposta.url != endereco else None,
                       "tipo": resposta.cabecalhos.get("content-type") or resposta.cabecalhos.get("Content-Type"),
                       "bytes": len(resposta.corpo), "segundos": resposta.segundos,
                       "titulo": titulo.group(1).strip() if titulo else None,
                       "menciona_creative_commons": "Creative Commons" in corpo, "achados": achados})
    gravar("m10_outras_fontes", __doc__.splitlines()[0], m, {
        "tipo": "uma requisição por endereço; registra o que respondeu, não o conteúdo das bases",
        "respondem_200": sum(1 for linha in linhas if linha.get("status") == 200),
        "sondas": linhas,
    })


if __name__ == "__main__":
    main()
