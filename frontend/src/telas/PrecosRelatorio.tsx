import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type ProdutoPreco } from "../api";
import { useDados } from "../componentes/useDados";
import { dataBR, reais } from "../formato";
import {
  BarraFiltro, FILTRO_VAZIO, baixarPrecosExcel, contarProdutos, filtrarGrupos, type FiltroPrecos,
} from "./precosFiltro";

const porUn = (centavos: number, un: string) => `${reais(centavos)}/${un}`;
const pct = (n: number) => `${n > 0 ? "+" : ""}${n.toLocaleString("pt-BR", { maximumFractionDigits: 1 })}%`;

/**
 * Relatório de Preços em "planilha": todos os produtos numa tabela só, em ordem alfabética
 * por categoria, com filtro, comparação entre lojas e variação no tempo. Exporta Excel e PDF.
 */
export default function PrecosRelatorio() {
  const { dados, erro } = useDados(() => api.precos(), []);
  const [filtro, setFiltro] = useState<FiltroPrecos>(FILTRO_VAZIO);

  const cabecalho = (
    <header className="topo">
      <h1>Preços — relatório</h1>
      <div className="rel-acoes nao-imprimir">
        <Link className="botao" to="/precos">← Voltar</Link>
        <button className="botao" onClick={() => baixarPrecosExcel()}>⬇ Excel</button>
        <button className="botao" onClick={() => window.print()}>⎙ PDF</button>
      </div>
    </header>
  );

  if (erro) return <>{cabecalho}<p className="erro">{erro}</p></>;
  if (!dados) return <>{cabecalho}<p className="suave">Carregando…</p></>;

  const grupos = filtrarGrupos(dados.grupos, filtro);
  const mostrados = contarProdutos(grupos);
  const linhas = grupos.flatMap((g) => g.produtos.map((p) => ({ categoria: g.categoria, p })));

  return (
    <>
      {cabecalho}
      <p className="dica nao-imprimir" style={{ marginTop: -8, maxWidth: 720 }}>
        Todos os produtos numa planilha só: preço atual, <b>variação</b> (última compra × anterior),
        <b> faixa no tempo</b> (menor/média/maior) e <b>onde está mais barato</b>. O Excel traz também
        as abas <i>Preço por loja</i> e <i>Histórico</i>. Use o filtro para achar um produto.
      </p>

      <BarraFiltro grupos={dados.grupos} filtro={filtro} aoMudar={setFiltro} />
      <p className="rel-intervalo">
        {mostrados} {mostrados === 1 ? "produto" : "produtos"}
        {mostrados !== dados.resumo.produtos && ` de ${dados.resumo.produtos}`} · {dados.resumo.lojas} lojas
      </p>

      {linhas.length === 0 ? (
        <div className="cartao-painel espaco">
          <p className="vazio">Nenhum produto encontrado com esse filtro.</p>
        </div>
      ) : (
        <div className="cartao-painel espaco">
          <table className="tabela tabela-planilha">
            <thead><tr>
              <th>Categoria</th><th>Produto</th>
              <th className="num">Preço agora</th><th className="num">Variação</th>
              <th className="num">Menor</th><th className="num">Média</th><th className="num">Maior</th>
              <th className="num">Compras</th><th>Comparar lojas</th>
            </tr></thead>
            <tbody>
              {linhas.map(({ categoria, p }) => <Linha key={p.nome + p.unidade} categoria={categoria} p={p} />)}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function Linha({ categoria, p }: { categoria: string; p: ProdutoPreco }) {
  const v = p.variacao_pct;
  return (
    <tr>
      <td>{categoria}</td>
      <td>{p.nome} <small>({p.unidade})</small></td>
      <td className="num">{porUn(p.preco_atual_centavos, p.unidade)}
        <small className="dica-linha">{dataBR(p.data_atual)} · {p.loja_atual}</small></td>
      <td className="num">{v == null
        ? <small className="suave">1ª compra</small>
        : <b className={v > 0 ? "neg" : v < 0 ? "pos" : "suave"}>{v > 0 ? "↑" : v < 0 ? "↓" : "="} {pct(v)}</b>}
        {p.data_anterior && <small className="dica-linha">de {dataBR(p.data_anterior)}</small>}</td>
      <td className="num">{reais(p.menor_centavos)}<small className="dica-linha">{dataBR(p.menor_data)}</small></td>
      <td className="num">{reais(p.media_centavos)}</td>
      <td className="num">{reais(p.maior_centavos)}</td>
      <td className="num">{p.compras}<small className="dica-linha">{p.lojas} loja(s)</small></td>
      <td>{p.por_loja.length > 1
        ? <ul className="planilha-lojas">
            {p.por_loja.map((l) => (
              <li key={l.loja} className={l.loja === p.melhor_loja ? "melhor" : ""}>
                {l.loja} <b>{reais(l.preco_centavos)}</b>{l.loja === p.melhor_loja && " ✓"}</li>
            ))}
          </ul>
        : <small className="suave">uma loja só</small>}</td>
    </tr>
  );
}
