import { useState } from "react";
import { api, type Transacao } from "../api";
import { dataBR, reais } from "../formato";
import EditarTransacao from "./EditarTransacao";
import Modal from "./Modal";
import { useDados } from "./useDados";

/** Período: um mês (como o Dashboard) ou um intervalo (como os Relatórios). */
export type Periodo = { competencia: string } | { ini: string; fim: string };

/**
 * Drill-down "ver os itens": ao clicar no nome de uma categoria ou na coluna do
 * gráfico, abre um quadro POR CIMA da tela com os lançamentos que formam aquele
 * número, quebrados por subcategoria. O total aqui bate com o número clicado.
 */
export default function DrilldownCategoria({ categoria, tipo, periodo, aoFechar, aoAtualizar }: {
  categoria: { id: number; nome: string };
  tipo: "receita" | "despesa";
  periodo: Periodo;
  aoFechar: () => void;
  aoAtualizar?: () => void;
}) {
  const chave = "competencia" in periodo ? periodo.competencia : `${periodo.ini}..${periodo.fim}`;
  const det = useDados(
    () => api.categoriaDetalhe({ categoria_id: categoria.id, tipo, ...periodo }),
    [categoria.id, tipo, chave],
  );
  const [editando, setEditando] = useState<Transacao | null>(null);

  const abrir = (transacao_id: number) =>
    api.transacao(transacao_id).then(setEditando).catch(() => {});

  const d = det.dados;
  const umaSub = d && d.subcategorias.length === 1 && d.subcategorias[0].categoria_id === categoria.id;

  return (
    <Modal titulo={`${categoria.nome} — ${tipo === "receita" ? "receitas" : "despesas"}`} aoFechar={aoFechar}>
      <div className="drilldown">
        {det.erro && <p className="erro">{det.erro}</p>}
        {!d && !det.erro && <p>Carregando…</p>}
        {d && (
          <>
            <p className="drilldown-total">
              Total: <strong>{reais(d.total)}</strong>
              <span className="suave"> · {"competencia" in periodo
                ? periodo.competencia.split("-").reverse().join("/")
                : `${dataBR(periodo.ini)} a ${dataBR(periodo.fim)}`}</span>
            </p>
            {d.subcategorias.length === 0 && <p className="vazio">Nenhum lançamento no período.</p>}
            {d.subcategorias.map((g) => (
              <section key={g.categoria_id} className="drilldown-grupo">
                {!umaSub && (
                  <h3>
                    <span className="ponto" style={{ background: g.cor }} /> {g.categoria}
                    <span className="suave"> {reais(g.total)}</span>
                  </h3>
                )}
                <table className="tabela compacta">
                  <tbody>
                    {g.itens.map((i, n) => (
                      <tr key={`${i.transacao_id}-${n}`} className="clicavel"
                          onClick={() => abrir(i.transacao_id)}>
                        <td className="suave">{dataBR(i.data)}</td>
                        <td>
                          {i.descricao}
                          {i.origem === "item" && <span className="etiqueta"> item</span>}
                          {i.pago === 0 && <span className="etiqueta pendente"> pendente</span>}
                        </td>
                        <td className="suave">{i.cartao ?? i.conta ?? ""}</td>
                        <td className="num">{reais(i.valor_centavos)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
            ))}
            <p className="suave drilldown-dica">Clique em um lançamento para abri-lo e, se precisar, trocar a categoria.</p>
          </>
        )}
      </div>
      {editando && (
        <EditarTransacao transacao={editando} aoFechar={() => setEditando(null)}
          aoSalvar={() => { setEditando(null); det.recarregar(); aoAtualizar?.(); }} />
      )}
    </Modal>
  );
}
