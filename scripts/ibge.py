"""Baixa do IBGE: população por município, nomes de municípios, nomes das classes CNAE e malhas.
Roda no GitHub Actions (o IBGE responde para servidores fora do Brasil). Saída em data/ibge e data/geo."""
import json
import os
import time

import requests

S = requests.Session()
S.headers["User-Agent"] = "mapa-de-risco-brasil (github.com/jmarcelogomesparreira-ship-it/mapa-de-risco-brasil)"
UFS = ["RO", "AC", "AM", "RR", "PA", "AP", "TO", "MA", "PI", "CE", "RN", "PB", "PE", "AL", "SE", "BA",
       "MG", "ES", "RJ", "SP", "PR", "SC", "RS", "MS", "MT", "GO", "DF"]
os.makedirs("data/ibge", exist_ok=True)
os.makedirs("data/geo", exist_ok=True)
status = {}


def get(url):
    for i in range(4):
        try:
            r = S.get(url, timeout=(20, 300))
            r.raise_for_status()
            return r
        except Exception as e:
            print("falhou", url, e, flush=True)
            time.sleep(8 * (i + 1))
    return None


# população estimada (SIDRA 6579, variável 9324), último ano
r = get("https://apisidra.ibge.gov.br/values/t/6579/n6/all/v/9324/p/last")
if r is not None:
    linhas = r.json()[1:]
    pop = {x["D1C"][:6]: int(x["V"]) for x in linhas if x.get("V", "").isdigit()}
    json.dump({"ano": linhas[0].get("D3N") if linhas else None, "pop": pop}, open("data/ibge/populacao.json", "w"), separators=(",", ":"))
    status["populacao"] = len(pop)

r = get("https://servicodados.ibge.gov.br/api/v1/localidades/municipios")
if r is not None:
    nomes = {str(m["id"])[:6]: m["nome"] for m in r.json()}
    json.dump(nomes, open("data/ibge/municipios.json", "w"), ensure_ascii=False, separators=(",", ":"))
    status["municipios"] = len(nomes)

r = get("https://servicodados.ibge.gov.br/api/v2/cnae/classes")
if r is not None:
    cnae = {str(c["id"])[:4]: c["descricao"] for c in r.json()}
    json.dump(cnae, open("data/ibge/cnae.json", "w"), ensure_ascii=False, separators=(",", ":"))
    status["cnae"] = len(cnae)

base = "https://servicodados.ibge.gov.br/api/v3/malhas"
r = get(f"{base}/paises/BR?intrarregiao=UF&formato=application/vnd.geo+json&qualidade=minima")
if r is not None:
    open("data/geo/BR.json", "w").write(r.text)
    status["malha_BR"] = True
for uf in UFS:
    r = get(f"{base}/estados/{uf}?intrarregiao=municipio&formato=application/vnd.geo+json&qualidade=minima")
    if r is not None:
        open(f"data/geo/{uf}.json", "w").write(r.text)
        status[f"malha_{uf}"] = True

json.dump(status, open("data/ibge/status.json", "w"), indent=1)
print(status)
