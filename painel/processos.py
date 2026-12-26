"""Matar um processo com todos os descendentes.

No Windows, matar só o pai deixa os filhos vivos segurando o pipe da saída (ex.: um git-remote-https
órfão): quem lê a saída fica pendurado para sempre. Os filhos são listados antes de matar o pai, porque
depois disso o órfão já não aparece como descendente.
"""
import psutil


def matar_arvore(pid):
    try:
        pai = psutil.Process(pid)
        filhos = pai.children(recursive=True)
    except psutil.Error:  # já saiu
        return
    for p in filhos + [pai]:
        try:
            p.kill()
        except psutil.Error:
            pass
