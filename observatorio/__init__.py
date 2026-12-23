"""Primeira versão: da pesquisa de preços do Compras.gov.br ao site estático.

- `precos.py`: contrato de dados, chave, unidade, valor atípico e unidade a conferir;
- `fornecedores.py`: cruzamento com o cadastro do CNPJ, mascaramento e lista de quem fornece;
- `exportar.py`: Parquet, JSON e CSV já mascarados, manifesto, conciliação e travas;
- `site.py`: páginas estáticas, montadas só a partir dos JSON já mascarados;
- `gerar.py`: a geração inteira a partir do cache local ou de uma coleta pronta, sem rede;
- `coletar.py`: coleta retomável, com checkpoint por consulta, e anexos de versão com o acervo mascarado.

Só o comando `coletar` de `coletar.py` usa a rede.

As regras de documento, mascaramento, critério de julgamento, quartis e escape de texto são as de
`investigacao/`, importadas de lá. Este pacote não repete nenhuma delas.
"""
