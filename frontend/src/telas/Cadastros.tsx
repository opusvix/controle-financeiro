import { useState } from "react";
import { api, type Categoria } from "../api";
import { useDados } from "../componentes/useDados";

export default function Cadastros() {
  const categorias = useDados(api.categorias);
  const tags = useDados(api.tags);
  const [tipo, setTipo] = useState<"despesa" | "receita">("despesa");
  const [novaCat, setNovaCat] = useState({ nome: "", pai_id: "" });
  const [novaTag, setNovaTag] = useState("");
  const [erro, setErro] = useState<string | null>(null);
  const daVez = categorias.dados?.filter((c) => c.tipo === tipo) ?? [];
  const maes = daVez.filter((c) => c.pai_id === null);

  async function criarCategoria() {
    if (!novaCat.nome.trim()) return;
    const mae = maes.find((m) => String(m.id) === novaCat.pai_id);
    try {
      await api.criarCategoria({ nome: novaCat.nome.trim(), tipo,
        pai_id: mae ? mae.id : null, cor: mae?.cor ?? "#6b7280" });
      setNovaCat({ nome: "", pai_id: novaCat.pai_id }); setErro(null); categorias.recarregar();
    } catch (e) { setErro((e as Error).message); }
  }

  async function alternarFixa(c: Categoria) {
    try { await api.editarCategoria(c.id, { fixa: !c.fixa }); categorias.recarregar(); }
    catch (e) { setErro((e as Error).message); }
  }
  // Fixa (conta da casa) x variável: a subcategoria herda a marca da categoria-mãe.
  const Marca = ({ c, herdada }: { c: Categoria; herdada?: boolean }) => tipo !== "despesa" ? null : herdada
    ? <span className="marca-fixa sim herdada" title="Herdada da categoria-mãe">fixa</span>
    : <button className={`marca-fixa${c.fixa ? " sim" : ""}`} onClick={() => alternarFixa(c)}
        title="Clique para alternar entre despesa fixa e variável">{c.fixa ? "fixa" : "variável"}</button>;

  const [editId, setEditId] = useState<number | null>(null);
  const [nomeEdit, setNomeEdit] = useState("");

  function comecarEdicao(c: Categoria) { setEditId(c.id); setNomeEdit(c.nome); setErro(null); }
  async function salvarNome(c: Categoria) {
    const nome = nomeEdit.trim();
    if (!nome || nome === c.nome) { setEditId(null); return; }
    try { await api.editarCategoria(c.id, { nome }); setEditId(null); setErro(null); categorias.recarregar(); }
    catch (e) { setErro((e as Error).message); }
  }
  async function arquivar(c: Categoria, ativa: boolean) {
    try { await api.editarCategoria(c.id, { ativa }); setErro(null); categorias.recarregar(); }
    catch (e) { setErro((e as Error).message); }
  }
  async function apagar(c: Categoria) {
    if (!confirm(`Apagar a categoria "${c.nome}"? Só dá certo se ela não tiver lançamentos nem `
                 + `subcategorias — se tiver, arquive no lugar.`)) return;
    try { await api.apagarCategoria(c.id); setErro(null); categorias.recarregar(); }
    catch (e) { setErro((e as Error).message); }
  }

  // Uma categoria na árvore, com renomear / arquivar / apagar. A mãe passa herdaFixa.
  const No = ({ c, herdaFixa }: { c: Categoria; herdaFixa?: boolean }) => (
    <span className={`cat-no${c.ativa ? "" : " arquivada"}`}>
      {editId === c.id ? (
        <>
          <input className="cat-rename" value={nomeEdit} autoFocus
            onChange={(e) => setNomeEdit(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") salvarNome(c); if (e.key === "Escape") setEditId(null); }} />
          <button className="link" onClick={() => salvarNome(c)}>Salvar</button>
          <button className="link" onClick={() => setEditId(null)}>Cancelar</button>
        </>
      ) : (
        <>
          {c.nome}{!c.ativa && <span className="etiqueta"> arquivada</span>}
          <Marca c={c} herdada={herdaFixa} />
          <span className="cat-acoes">
            <button className="link" onClick={() => comecarEdicao(c)} title="Renomear">✎</button>
            {c.ativa
              ? <button className="link" onClick={() => arquivar(c, false)} title="Arquivar">Arquivar</button>
              : <button className="link" onClick={() => arquivar(c, true)} title="Reativar">Reativar</button>}
            <button className="link perigo" onClick={() => apagar(c)} title="Apagar">Apagar</button>
          </span>
        </>
      )}
    </span>
  );

  async function criarTag() {
    if (!novaTag.trim()) return;
    try { await api.criarTag({ nome: novaTag.trim() }); setNovaTag(""); setErro(null); tags.recarregar(); }
    catch (e) { setErro((e as Error).message); }
  }

  return (
    <>
      <header className="topo"><h1>Cadastros</h1></header>
      {erro && <p className="erro">{erro}</p>}
      <section className="grade-2">
        <div className="cartao-painel">
          <header>
            <h3>Categorias</h3>
            <div className="abas">
              <button className={tipo === "despesa" ? "sel" : ""} onClick={() => setTipo("despesa")}>Despesas</button>
              <button className={tipo === "receita" ? "sel" : ""} onClick={() => setTipo("receita")}>Receitas</button>
            </div>
          </header>
          <p className="dica">Categoria responde <b>o que</b> foi gasto (como uma conta contábil).
            Para <b>qual projeto</b>, use uma tag.
            {tipo === "despesa" && <> A marca <b>fixa</b> separa as contas da casa (luz, água, internet,
              plano de saúde) dos gastos variáveis no Dashboard.</>}</p>
          <ul className="arvore">
            {maes.map((m) => (
              <li key={m.id}><i style={{ background: m.cor }} /><No c={m} />
                <ul>{daVez.filter((c) => c.pai_id === m.id).map((c) => (
                  <li key={c.id}><No c={c} herdaFixa={!!m.fixa} /></li>))}</ul>
              </li>
            ))}
          </ul>
          <div className="linha-form">
            <input placeholder="Nova categoria" value={novaCat.nome}
              onChange={(e) => setNovaCat({ ...novaCat, nome: e.target.value })} />
            <select value={novaCat.pai_id} onChange={(e) => setNovaCat({ ...novaCat, pai_id: e.target.value })}>
              <option value="">(categoria principal)</option>
              {maes.filter((m) => m.ativa).map((m) => <option key={m.id} value={m.id}>dentro de {m.nome}</option>)}
            </select>
            <button className="primario" onClick={criarCategoria}>Adicionar</button>
          </div>
        </div>
        <div className="cartao-painel">
          <h3>Tags</h3>
          <p className="dica">Tags funcionam como centros de custo: CERCO FELINO, Empreendimentos, Viagem 2026…</p>
          <ul className="chips">{tags.dados?.map((t) => <li key={t.id}>{t.nome}</li>)}</ul>
          {tags.dados?.length === 0 && <p className="vazio">Nenhuma tag ainda.</p>}
          <div className="linha-form">
            <input placeholder="Nova tag" value={novaTag} onChange={(e) => setNovaTag(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && criarTag()} />
            <button className="primario" onClick={criarTag}>Adicionar</button>
          </div>
          <h3 className="espaco">Importar e exportar</h3>
          <p className="vazio">Importação do Mobills: rode <code>scripts\importar_mobills.bat ARQUIVO.xlsx</code> (simula primeiro e pede confirmação).</p>
        </div>
      </section>
    </>
  );
}
