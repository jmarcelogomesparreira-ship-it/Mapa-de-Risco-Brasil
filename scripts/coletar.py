"""
Mapa de Risco Brasil — coletor de dados.

Baixa as CATs (Comunicações de Acidente de Trabalho) dos dados abertos da
Dataprev/INSS, população do IBGE (SIDRA) e malhas do IBGE, e gera JSONs leves
em data/ para o site. Roda no GitHub Actions (mensal) — ninguém precisa rodar à mão.

Uso: python scripts/coletar.py
"""
import io
import json
import os
import re
import sys
import time
import unicodedata
import zipfile
from collections import Counter, defaultdict

import pandas as pd
import requests

DATA = "data"
CKAN = "https://dadosabertos.dataprev.gov.br/api/3/action/package_show"
DATASET = "inss-comunicacao-de-acidente-de-trabalho-cat"
S = requests.Session()
S.headers["User-Agent"] = "mapa-de-risco-brasil (github.com/jmarcelogomesparreira-ship-it/mapa-de-risco-brasil)"

UF_COD = {"11": "RO", "12": "AC", "13": "AM", "14": "RR", "15": "PA", "16": "AP", "17": "TO",
          "21": "MA", "22": "PI", "23": "CE", "24": "RN", "25": "PB", "26": "PE", "27": "AL", "28": "SE", "29": "BA",
          "31": "MG", "32": "ES", "33": "RJ", "35": "SP", "41": "PR", "42": "SC", "43": "RS",
          "50": "MS", "51": "MT", "52": "GO", "53": "DF"}


def norm(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def get(url, tentativas=4, timeout=(30, 600)):
    for i in range(tentativas):
        try:
            r = S.get(url, timeout=timeout)
            r.raise_for_status()
            return r
        except Exception as e:
            print(f"  falhou ({i+1}/{tentativas}) {url}: {e}", flush=True)
            time.sleep(10 * (i + 1))
    return None


# ---------- 1. descobrir os arquivos da CAT ----------
PORTAIS = [
    ("https://dadosabertos.inss.gov.br/api/3/action/package_show", [
        "inss-comunicacao-de-acidente-de-trabalho-cat",
        "comunicacoes-de-acidente-de-trabalho-cat-plano-de-dados-abertos-jun-2023-a-dez-2027"]),
    ("https://dados.gov.br/api/3/action/package_show", [
        "inss-comunicacao-de-acidente-de-trabalho-cat"]),
    (CKAN, [DATASET]),
]


def recursos_cat():
    out, vistos = [], set()
    for api, slugs in PORTAIS:
        for slug in slugs:
            r = get(f"{api}?id={slug}", tentativas=2, timeout=(20, 120))
            if r is None:
                continue
            try:
                res = r.json()["result"]["resources"]
            except Exception as e:
                print("  resposta inesperada", api, slug, e, flush=True)
                continue
            for x in res:
                u = x.get("url") or ""
                f = (x.get("format") or "").lower()
                chave = u.rsplit("/", 1)[-1].lower()
                if (u.lower().endswith((".csv", ".zip")) or f in ("csv", "zip")) and chave not in vistos:
                    vistos.add(chave)
                    out.append({"nome": x.get("name") or chave, "url": u})
        if out:
            print(f"fonte usada: {api} ({len(out)} arquivos)", flush=True)
            return out
    raise SystemExit("Nenhum portal da CAT respondeu (INSS, dados.gov.br, Dataprev).")


def ler_csv(raw):
    """Lê o CSV da CAT (latin-1 ou utf-8, ';'), achando a linha de cabeçalho."""
    if raw[:2] == b"PK":
        z = zipfile.ZipFile(io.BytesIO(raw))
        nome = [n for n in z.namelist() if n.lower().endswith(".csv")] or z.namelist()
        raw = z.read(nome[0])
    for enc in ("utf-8-sig", "latin-1"):
        try:
            txt = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    linhas = txt.splitlines()
    cab = 0
    for i, l in enumerate(linhas[:30]):
        n = norm(l)
        if "cbo" in n and ("cnae" in n or "agente" in n):
            cab = i
            break
    sep = ";" if linhas[cab].count(";") >= linhas[cab].count(",") else ","
    return pd.read_csv(io.StringIO("\n".join(linhas[cab:])), sep=sep, dtype=str,
                       on_bad_lines="skip", engine="python")


def mapear_colunas(cols):
    nc = {c: norm(c) for c in cols}

    def ach(*chaves, evitar=()):
        for c, n in nc.items():
            if all(k in n for k in chaves) and not any(e in n for e in evitar):
                return c
        return None

    m = {
        "data": ach("data", "acidente", evitar=(".1",)),
        "cbo": ach("cbo", evitar=(".1",)),
        "cnae": ach("cnae", evitar=(".1",)),
        "cnae_desc": ach("cnae", ".1"),
        "munic": ach("munic", "empregador", evitar=("uf",)),
        "uf_acid": ach("uf", "acidente"),
        "uf_emp": ach("uf", "empregador"),
        "obito": ach("obito"),
        "parte": ach("parte", "corpo"),
        "lesao": ach("natureza"),
        "agente": ach("agente"),
        "tipo": ach("tipo", "acidente"),
        "sexo": ach("sexo"),
        "nasc": ach("nascimento"),
        "emitente": ach("emitente"),
    }
    return m


def cod_desc(v):
    v = str(v or "").strip()
    m = re.match(r"^\{?ñ class\}?|^\{?n class\}?", v, re.I)
    if not v or v.lower() in ("nan", "{ñ class}", "{n class}", "ignorado", "{ñ class} {ñ class}") or m:
        return None, None
    m = re.match(r"^\s*([0-9.\-/]{2,8}[0-9])\s*[-–:]?\s*(.*)$", v)
    if m:
        cod = re.sub(r"\D", "", m.group(1))
        return cod, (m.group(2).strip() or None)
    return None, v


def ano_de(v, padrao):
    v = str(v or "")
    m = re.search(r"(19|20)\d{2}", v)
    if m:
        a = int(m.group(0))
        if 2000 <= a <= 2100:
            return a
    return padrao


def limpa(v):
    v = str(v or "").strip()
    if not v or v.lower() == "nan" or "class" in v.lower() or v.lower() in ("ignorado", "nao informado", "não informado"):
        return None
    return v[:80]


# ---------- 2. agregação ----------
class Agg:
    def __init__(self):
        self.ano = Counter(); self.ano_ob = Counter()
        self.uf = defaultdict(Counter); self.uf_ob = defaultdict(Counter)
        self.mun = defaultdict(Counter); self.mun_ob = defaultdict(Counter)
        self.mun_nome = {}
        self.mun_cnae = defaultdict(Counter); self.mun_cbo = defaultdict(Counter); self.mun_parte = defaultdict(Counter)
        self.cnae = defaultdict(Counter); self.cnae_ob = defaultdict(Counter); self.cnae_desc = {}
        self.cnae_uf = defaultdict(Counter); self.cnae_parte = defaultdict(Counter); self.cnae_agente = defaultdict(Counter)
        self.cnae_mun = defaultdict(Counter)
        self.uf_cnae = defaultdict(Counter)
        self.cbo = Counter(); self.cbo_ob = Counter(); self.cbo_desc = {}
        self.parte = defaultdict(Counter); self.lesao = defaultdict(Counter); self.agente = defaultdict(Counter)
        self.tipo = defaultdict(Counter); self.sexo = defaultdict(Counter); self.idade = defaultdict(Counter)
        self.mes = Counter()
        self.linhas = 0

    def add(self, df, m, ano_padrao):
        g = lambda k: df[m[k]] if m.get(k) and m[k] in df else pd.Series([None] * len(df))
        datas = g("data"); munic = g("munic"); cnae = g("cnae"); cnae_d = g("cnae_desc"); cbo = g("cbo")
        obito = g("obito"); parte = g("parte"); lesao = g("lesao"); agente = g("agente"); tipo = g("tipo")
        sexo = g("sexo"); nasc = g("nasc"); uf_acid = g("uf_acid"); uf_emp = g("uf_emp")
        for i in range(len(df)):
            self.linhas += 1
            dt = datas.iat[i]
            a = ano_de(dt, ano_padrao)
            if a is None:
                continue
            mm = re.search(r"(?:^|[/\-])(0[1-9]|1[0-2])(?:[/\-]|$)", str(dt or ""))
            if mm:
                self.mes[f"{a}-{mm.group(1)}"] += 1
            ob = 1 if norm(obito.iat[i]).startswith(("s", "1")) else 0
            mc, mn = cod_desc(munic.iat[i])
            uf = None
            if mc and len(mc) >= 6:
                mc = mc[:6]
                uf = UF_COD.get(mc[:2])
            if not uf:
                for col in (uf_emp, uf_acid):
                    u = str(col.iat[i] or "").strip()
                    u = UF_POR_NOME.get(norm(u), u.upper())
                    if u in UFNOME:
                        uf = u
                        break
            cc, cd = cod_desc(cnae.iat[i])
            if cc:
                cc = cc[:4].zfill(4)
                d2 = limpa(cnae_d.iat[i]) or cd
                if d2 and cc not in self.cnae_desc:
                    self.cnae_desc[cc] = d2
            bc, bd = cod_desc(cbo.iat[i])
            if bc:
                bc = bc[:6]
                if bd and bc not in self.cbo_desc:
                    self.cbo_desc[bc] = bd
            p = limpa(parte.iat[i]); l = limpa(lesao.iat[i]); ag = limpa(agente.iat[i])
            t = limpa(tipo.iat[i]); sx = limpa(sexo.iat[i])
            self.ano[a] += 1; self.ano_ob[a] += ob
            if uf:
                self.uf[uf][a] += 1; self.uf_ob[uf][a] += ob
                if cc: self.uf_cnae[uf][cc] += 1
            if mc and uf:
                self.mun[mc][a] += 1; self.mun_ob[mc][a] += ob
                if mn and mc not in self.mun_nome: self.mun_nome[mc] = mn
                if cc: self.mun_cnae[mc][cc] += 1
                if bc: self.mun_cbo[mc][bc] += 1
                if p: self.mun_parte[mc][p] += 1
            if cc:
                self.cnae[cc][a] += 1; self.cnae_ob[cc][a] += ob
                if uf: self.cnae_uf[cc][uf] += 1
                if p: self.cnae_parte[cc][p] += 1
                if ag: self.cnae_agente[cc][ag] += 1
                if mc: self.cnae_mun[cc][mc] += 1
            if bc:
                self.cbo[bc] += 1; self.cbo_ob[bc] += ob
            if p: self.parte[a][p] += 1
            if l: self.lesao[a][l] += 1
            if ag: self.agente[a][ag] += 1
            if t: self.tipo[a][t] += 1
            if sx: self.sexo[a][sx] += 1
            na = ano_de(nasc.iat[i], None)
            if na and 1930 < na < a:
                idade = a - na
                if 14 <= idade <= 80:
                    faixa = "14-17" if idade < 18 else "18-24" if idade < 25 else "25-34" if idade < 35 else \
                        "35-44" if idade < 45 else "45-54" if idade < 55 else "55-64" if idade < 65 else "65+"
                    self.idade[a][faixa] += 1


UFNOME = {"RO": "Rondônia", "AC": "Acre", "AM": "Amazonas", "RR": "Roraima", "PA": "Pará", "AP": "Amapá",
          "TO": "Tocantins", "MA": "Maranhão", "PI": "Piauí", "CE": "Ceará", "RN": "Rio Grande do Norte",
          "PB": "Paraíba", "PE": "Pernambuco", "AL": "Alagoas", "SE": "Sergipe", "BA": "Bahia",
          "MG": "Minas Gerais", "ES": "Espírito Santo", "RJ": "Rio de Janeiro", "SP": "São Paulo",
          "PR": "Paraná", "SC": "Santa Catarina", "RS": "Rio Grande do Sul", "MS": "Mato Grosso do Sul",
          "MT": "Mato Grosso", "GO": "Goiás", "DF": "Distrito Federal"}
UF_POR_NOME = {norm(n): s for s, n in UFNOME.items()}
MESES_VISTOS = set()


# ---------- 3. IBGE ----------
def populacao():
    """População estimada por município (SIDRA 6579), chave = código IBGE de 6 dígitos."""
    pop, ano = {}, None
    r = get("https://apisidra.ibge.gov.br/values/t/6579/n6/all/v/9324/p/last", timeout=300)
    if r is None:
        return pop, ano
    for row in r.json()[1:]:
        try:
            pop[row["D1C"][:6]] = int(row["V"])
            ano = row.get("D3N") or row.get("D3C")
        except Exception:
            pass
    return pop, ano


def nomes_municipios():
    r = get("https://servicodados.ibge.gov.br/api/v1/localidades/municipios", timeout=300)
    if r is None:
        return {}
    return {str(m["id"])[:6]: m["nome"] for m in r.json()}


def malhas():
    os.makedirs(f"{DATA}/geo", exist_ok=True)
    base = "https://servicodados.ibge.gov.br/api/v3/malhas"
    r = get(f"{base}/paises/BR?intrarregiao=UF&formato=application/vnd.geo+json&qualidade=minima")
    if r is not None:
        open(f"{DATA}/geo/BR.json", "w").write(r.text)
    for uf in UFNOME:
        r = get(f"{base}/estados/{uf}?intrarregiao=municipio&formato=application/vnd.geo+json&qualidade=minima")
        if r is not None:
            open(f"{DATA}/geo/{uf}.json", "w").write(r.text)


# ---------- 4. saída ----------
def top(counter, n):
    return [[k, v] for k, v in counter.most_common(n)]


def somar_anos(dd):
    tot = Counter()
    for c in dd.values():
        tot.update(c)
    return tot


def salvar(nome, obj):
    with open(f"{DATA}/{nome}", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def main():
    os.makedirs(f"{DATA}/municipios", exist_ok=True)
    meta = {"arquivos": [], "colunas": {}, "erros": []}
    rec = recursos_cat()
    print(f"{len(rec)} arquivos de CAT encontrados", flush=True)
    A = Agg()
    for x in rec:
        print("->", x["nome"], flush=True)
        r = get(x["url"])
        if r is None:
            meta["erros"].append(x["nome"]); continue
        try:
            df = ler_csv(r.content)
        except Exception as e:
            meta["erros"].append(f"{x['nome']}: {e}"); continue
        m = mapear_colunas(df.columns)
        meta["colunas"][x["nome"]] = {"lidas": list(df.columns)[:40], "mapa": m}
        # evita contar duas vezes o mesmo período (arquivos repetidos entre os dois conjuntos)
        if m.get("data"):
            meses = df[m["data"]].astype(str).str.extract(r"((?:19|20)\d{2})\D?(0[1-9]|1[0-2])")
            meses = (meses[0] + "-" + meses[1]).dropna()
            if len(meses) and meses.isin(MESES_VISTOS).mean() > 0.8:
                print("   pulado: período já lido em outro arquivo", flush=True)
                meta["erros"].append(f"{x['nome']}: duplicado, ignorado")
                continue
            MESES_VISTOS.update(meses.value_counts()[lambda s: s > 50].index)
        anos_nome = re.findall(r"(20\d{2})", x["nome"] + x["url"])
        A.add(df, m, int(anos_nome[0]) if anos_nome else None)
        meta["arquivos"].append({"nome": x["nome"], "linhas": len(df)})
        del df

    pop, pop_ano = populacao()
    nomes = nomes_municipios()
    malhas()

    anos = sorted(A.ano)
    # anos com cobertura completa (12 meses)
    meses_por_ano = Counter(k[:4] for k in A.mes)
    completos = [a for a in anos if meses_por_ano.get(str(a), 0) >= 12] or anos

    pop_uf = Counter()
    for c, p in pop.items():
        u = UF_COD.get(c[:2])
        if u: pop_uf[u] += p

    resumo = {
        "atualizado": time.strftime("%Y-%m-%d"),
        "fonte": "CAT — Dataprev/INSS (dados abertos); população e malhas — IBGE",
        "anos": anos, "anos_completos": completos, "pop_ano": pop_ano,
        "linhas_lidas": A.linhas,
        "brasil": {str(a): [A.ano[a], A.ano_ob[a]] for a in anos},
        "mes": dict(sorted(A.mes.items())),
        "uf": {u: {"nome": UFNOME[u], "pop": pop_uf.get(u),
                    "anos": {str(a): [A.uf[u][a], A.uf_ob[u][a]] for a in anos if A.uf[u][a]},
                    "cnae": top(A.uf_cnae[u], 8)} for u in UFNOME},
        "cnae": [{"cod": c, "desc": A.cnae_desc.get(c, ""), "acid": sum(A.cnae[c].values()),
                  "obitos": sum(A.cnae_ob[c].values()),
                  "anos": {str(a): [A.cnae[c][a], A.cnae_ob[c][a]] for a in anos if A.cnae[c][a]}}
                 for c in sorted(A.cnae, key=lambda k: -sum(A.cnae[k].values()))],
        "cbo": [{"cod": c, "desc": A.cbo_desc.get(c, ""), "acid": n, "obitos": A.cbo_ob[c]} for c, n in A.cbo.most_common(150)],
        "parte": {str(a): top(A.parte[a], 40) for a in anos},
        "lesao": {str(a): top(A.lesao[a], 15) for a in anos},
        "agente": {str(a): top(A.agente[a], 15) for a in anos},
        "tipo": {str(a): top(A.tipo[a], 6) for a in anos},
        "sexo": {str(a): top(A.sexo[a], 4) for a in anos},
        "idade": {str(a): dict(A.idade[a]) for a in anos},
    }
    salvar("resumo.json", resumo)

    # detalhe por setor (top 400 CNAEs)
    det = {}
    for item in resumo["cnae"][:400]:
        c = item["cod"]
        det[c] = {"uf": dict(A.cnae_uf[c]), "parte": top(A.cnae_parte[c], 8), "agente": top(A.cnae_agente[c], 8),
                  "mun": [[m, n, A.mun_nome.get(m) or nomes.get(m, "")] for m, n in A.cnae_mun[c].most_common(15)]}
    salvar("cnae_detalhe.json", det)

    # municípios por UF
    por_uf = defaultdict(dict)
    for mc in set(A.mun) | set(pop):
        uf = UF_COD.get(mc[:2])
        if not uf: continue
        tot = sum(A.mun[mc].values())
        por_uf[uf][mc] = {
            "n": nomes.get(mc) or A.mun_nome.get(mc, mc), "pop": pop.get(mc),
            "a": {str(a): [A.mun[mc][a], A.mun_ob[mc][a]] for a in anos if A.mun[mc][a]},
            "t": tot,
            "cnae": top(A.mun_cnae[mc], 8) if tot else [],
            "cbo": [[c, n, A.cbo_desc.get(c, "")] for c, n in A.mun_cbo[mc].most_common(6)] if tot else [],
            "parte": top(A.mun_parte[mc], 6) if tot else [],
        }
    for uf, d in por_uf.items():
        salvar(f"municipios/{uf}.json", d)
    # índice leve de busca
    salvar("busca.json", [[mc, v["n"], uf, v["t"]] for uf, d in por_uf.items() for mc, v in d.items()])
    salvar("cnae_desc.json", {**A.cnae_desc})
    meta["pop_municipios"] = len(pop)
    salvar("meta.json", meta)
    print("ok", A.linhas, "linhas; anos", anos, flush=True)


if __name__ == "__main__":
    sys.exit(main())
