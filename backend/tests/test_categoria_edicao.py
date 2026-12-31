"""Edição de categorias: renomear, arquivar e apagar (com as travas)."""


def _id(cliente, nome):
    cats = cliente.get("/api/categorias").json()
    return next(c["id"] for c in cats if c["nome"] == nome)


def test_renomear_categoria(cliente):
    cid = _id(cliente, "Mercado")
    r = cliente.patch(f"/api/categorias/{cid}", json={"nome": "Supermercado"})
    assert r.status_code == 200 and r.json()["nome"] == "Supermercado"
    assert any(c["nome"] == "Supermercado" for c in cliente.get("/api/categorias").json())


def test_renomear_para_nome_existente_no_mesmo_nivel_falha(cliente):
    cid = _id(cliente, "Hortifruti")
    r = cliente.patch(f"/api/categorias/{cid}", json={"nome": "Mercado"})
    assert r.status_code == 409


def test_arquivar_some_dos_seletores_mas_fica_no_historico(cliente):
    cid = _id(cliente, "Dentista")
    assert cliente.patch(f"/api/categorias/{cid}", json={"ativa": False}).status_code == 200
    ativas = cliente.get("/api/categorias?incluir_arquivadas=false").json()
    assert all(c["id"] != cid for c in ativas)
    todas = cliente.get("/api/categorias").json()
    assert any(c["id"] == cid for c in todas)


def test_apagar_categoria_com_lancamento_bloqueia_e_sugere_arquivar(cliente):
    cid = _id(cliente, "Mercado")
    conta_id = cliente.get("/api/contas").json()[0]["id"]
    r0 = cliente.post("/api/transacoes", json={
        "tipo": "despesa", "descricao": "Compra", "valor_centavos": 5000,
        "data": "2026-09-10", "conta_id": conta_id, "categoria_id": cid})
    assert r0.status_code == 201, r0.text
    r = cliente.delete(f"/api/categorias/{cid}")
    assert r.status_code == 409 and "rquiv" in r.json()["detail"]


def test_apagar_mae_com_subcategorias_bloqueia(cliente):
    cid = _id(cliente, "Alimentação")
    r = cliente.delete(f"/api/categorias/{cid}")
    assert r.status_code == 409 and "subcategoria" in r.json()["detail"]


def test_apagar_categoria_vazia_funciona(cliente):
    criada = cliente.post("/api/categorias", json={"nome": "Temporária", "tipo": "despesa"}).json()
    assert cliente.delete(f"/api/categorias/{criada['id']}").status_code == 204
    assert all(c["id"] != criada["id"] for c in cliente.get("/api/categorias").json())


def test_obter_uma_transacao_e_sugestoes_convivem(cliente):
    conta_id = cliente.get("/api/contas").json()[0]["id"]
    cid = _id(cliente, "Mercado")
    nova = cliente.post("/api/transacoes", json={
        "tipo": "despesa", "descricao": "Compra teste", "valor_centavos": 5000,
        "data": "2026-09-10", "conta_id": conta_id, "categoria_id": cid}).json()
    tid = nova[0]["id"] if isinstance(nova, list) else nova["id"]
    r = cliente.get(f"/api/transacoes/{tid}")
    assert r.status_code == 200 and r.json()["descricao"] == "Compra teste"
    # A rota /transacoes/{id} não pode engolir /transacoes/sugestoes-descricao.
    s = cliente.get("/api/transacoes/sugestoes-descricao", params={"termo": "compra", "tipo": "despesa"})
    assert s.status_code == 200 and isinstance(s.json(), list)
