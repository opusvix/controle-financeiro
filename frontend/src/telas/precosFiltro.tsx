import { api, type GrupoPreco } from "../api";

/** Filtro da tela de Preços: texto do produto + categoria. "" = sem filtro. */
export type FiltroPrecos = { busca: string; categoria: string };

export const FILTRO_VAZIO: FiltroPrecos = { busca: "", categoria: "" };

const semAcento = (s: string) =>
  s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().trim();

/** Aplica o filtro aos grupos, mantendo a ordem e descartando categorias que ficaram vazias. */
export function filtrarGrupos(grupos: GrupoPreco[], f: FiltroPrecos): GrupoPreco[] {
  const termos = semAcento(f.busca).split(/\s+/).filter(Boolean);
  const casa = (nome: string) => {
    const n = semAcento(nome);
    return termos.every((t) => n.includes(t));
  };
  return grupos
    .filter((g) => !f.categoria || g.categoria === f.categoria)
    .map((g) => ({ ...g, produtos: g.produtos.filter((p) => casa(p.nome)) }))
    .filter((g) => g.produtos.length > 0);
}

export function contarProdutos(grupos: GrupoPreco[]): number {
  return grupos.reduce((s, g) => s + g.produtos.length, 0);
}

/** Barra de filtro reutilizada na aba Preços e no relatório. */
export function BarraFiltro(
  { grupos, filtro, aoMudar }:
  { grupos: GrupoPreco[]; filtro: FiltroPrecos; aoMudar: (f: FiltroPrecos) => void },
) {
  // categorias na mesma ordem em que vêm (A→Z, com "(sem categoria)" por último).
  const categorias = grupos.map((g) => g.categoria);
  return (
    <div className="precos-filtro nao-imprimir">
      <input
        type="search"
        placeholder="🔎 Filtrar produto pelo nome…"
        value={filtro.busca}
        onChange={(e) => aoMudar({ ...filtro, busca: e.target.value })}
        aria-label="Filtrar produto pelo nome"
      />
      <select
        value={filtro.categoria}
        onChange={(e) => aoMudar({ ...filtro, categoria: e.target.value })}
        aria-label="Filtrar por categoria"
      >
        <option value="">Todas as categorias</option>
        {categorias.map((c) => <option key={c} value={c}>{c}</option>)}
      </select>
      {(filtro.busca || filtro.categoria) && (
        <button className="btn-limpar" onClick={() => aoMudar(FILTRO_VAZIO)}>Limpar</button>
      )}
    </div>
  );
}

/** Baixa a planilha Excel dos preços (janela "Salvar como" onde o navegador suporta). */
export async function baixarPrecosExcel(meses = 24) {
  const nome = `precos_${new Date().toISOString().slice(0, 10)}.xlsx`;
  const resp = await fetch(api.urlPrecosXlsx(meses));
  const blob = await resp.blob();
  const picker = (window as unknown as {
    showSaveFilePicker?: (o: unknown) => Promise<{
      createWritable: () => Promise<{ write: (b: Blob) => Promise<void>; close: () => Promise<void> }>;
    }>;
  }).showSaveFilePicker;
  if (picker) {
    try {
      const handle = await picker({
        suggestedName: nome,
        types: [{ description: "Planilha Excel (.xlsx)",
          accept: { "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": [".xlsx"] } }],
      });
      const w = await handle.createWritable();
      await w.write(blob);
      await w.close();
      return;
    } catch (e) {
      if ((e as DOMException).name === "AbortError") return;   // o usuário cancelou
      // outro erro (ex.: permissão): cai no download comum
    }
  }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = nome;
  a.click();
  URL.revokeObjectURL(a.href);
}
