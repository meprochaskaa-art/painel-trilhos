#!/usr/bin/env python3
"""Coletor para o GitHub Actions: roda UMA vez, busca status e notícias e grava
status.json e noticias.json na pasta indicada (mesmo formato do servidor local).
Uso: python coletor.py PASTA"""
import json, os, sys
import servidor  # reaproveita os mesmos leitores do servidor.py


def gravar(pasta, nome, dados):
    with open(os.path.join(pasta, nome), "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False)


def main(pasta):
    os.makedirs(pasta, exist_ok=True)
    servidor.atualizar_status()
    servidor.atualizar_noticias()
    st, nt = servidor.ESTADO["status"], servidor.ESTADO["news"]
    lidas = [n for n, v in st["lines"].items() if v.get("s") != "semdados"]
    print(f"[coletor] status: {len(lidas)} linhas lidas | notícias: {len(nt['items'])} itens")
    # só sobrescreve o que já estava publicado se desta vez a leitura deu certo
    if st.get("updated") and lidas:
        gravar(pasta, "status.json", st)
    else:
        print("[coletor] AVISO: status não lido; mantendo o arquivo anterior.")
    if nt.get("items"):
        gravar(pasta, "noticias.json", nt)
    else:
        print("[coletor] AVISO: notícias não lidas; mantendo o arquivo anterior.")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "publicado")
