"""Medição 12: o que o registro local de chamadas mostra sobre limites e tempo de resposta.

Lê dados/cache/_registro.jsonl, onde o cliente anota cada chamada de rede da investigação, e
o uso do teto por fonte. Não faz nenhuma chamada. Responde: quantas requisições cada fonte
recebeu, quantas voltaram 429 ou 403, quanto demoraram e quais consultas não responderam.

Só pode ser refeita na máquina que guardou o registro, que fica fora do Git.

Rodar: python -m investigacao.m12_registro_de_chamadas
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

from investigacao import estatistica
from investigacao.coleta import PASTA_CACHE, TEMPO_LIMITE, Coletor
from investigacao.comum import Medicao, gravar


def tipo_de_consulta(url: str) -> str:
    caminho = url.split("?")[0].split("/", 3)[-1]
    caminho = re.sub(r"\d{8,}", "N", caminho)
    return re.sub(r"/N/compras/\d+/\d+/", "/N/compras/A/S/", caminho)[:90]


def main() -> None:
    chamadas = [json.loads(linha) for linha in (PASTA_CACHE / "_registro.jsonl").open(encoding="utf-8")]
    coletor = Coletor()
    uso = coletor.orcamento()
    por_fonte = defaultdict(list)
    for chamada in chamadas:
        por_fonte[chamada["dominio"]].append(chamada)
    fontes = []
    for dominio, lista in sorted(por_fonte.items(), key=lambda par: -len(par[1])):
        tempos = sorted(chamada["segundos"] for chamada in lista if chamada["status"] == 200)
        status = Counter(str(chamada["status"]) for chamada in lista)
        fontes.append({
            "fonte": dominio, "teto": coletor.catalogo["fontes"].get(dominio, {}).get("teto"),
            "requisicoes_contadas_no_teto": uso.get(dominio, {}).get("requisicoes"),
            "chamadas_no_registro": len(lista), "por_status": dict(sorted(status.items())),
            "respostas_429_ou_403": status.get("429", 0) + status.get("403", 0),
            "sem_resposta_em_%d_s" % TEMPO_LIMITE: status.get("0", 0),
            "segundos_das_respostas_200": {
                "mediana": estatistica.quantil(tempos, 0.5), "p90": estatistica.quantil(tempos, 0.9),
                "maximo": tempos[-1]} if tempos else None,
            "primeira_chamada": lista[0]["quando"], "ultima_chamada": lista[-1]["quando"],
            "cabecalhos_de_limite_vistos": sorted({nome for chamada in lista for nome in chamada.get("cabecalhos", {})
                                                   if nome.lower().startswith(("x-rate", "ratelimit", "retry-after"))}),
        })
    falhas = Counter()
    for chamada in chamadas:
        if chamada["status"] == 0:
            falhas[f'{chamada["dominio"]}/{tipo_de_consulta(chamada["url"])}'] += 1
    lentas = sorted((chamada for chamada in chamadas if chamada["status"] == 200), key=lambda c: -c["segundos"])[:8]

    medicao = Medicao(coletor)
    medicao.primeira, medicao.ultima = chamadas[0]["quando"], chamadas[-1]["quando"]
    gravar("m12_registro_de_chamadas", __doc__.splitlines()[0], medicao, {
        "tipo": "contagem sobre o registro local de chamadas da investigação",
        "intervalo_minimo_entre_chamadas_segundos": coletor.catalogo["intervalo"],
        "chamadas": len(chamadas),
        "fontes": fontes,
        "consultas_sem_resposta": [{"consulta": consulta, "tentativas": quantidade} for consulta, quantidade in falhas.most_common()],
        "respostas_200_mais_lentas": [{"consulta": f'{c["dominio"]}/{tipo_de_consulta(c["url"])}',
                                       "segundos": c["segundos"],
                                       "pagina": (re.search(r"[?&]pagina=(\d+)", c["url"]) or [None, None])[1]} for c in lentas],
    })


if __name__ == "__main__":
    main()
