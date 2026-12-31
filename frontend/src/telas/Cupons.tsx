import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type Categoria, type CupomLido } from "../api";
import SeletorPasta from "../componentes/SeletorPasta";
import { useDados } from "../componentes/useDados";
import { dataBR, paraCentavos, reais } from "../formato";

/** Centavos -> "4,99" (sem o R$), para editar dentro da tabela. */
const valorEdit = (centavos: number) => (centavos / 100).toFixed(2).replace(".", ",");

export default function Cupons() {
  const categorias = useDados(api.categorias);
  const contas = useDados(api.contas);
  const cartoes = useDados(api.cartoes);
  const saude = useDados(api.saude);
  const leituraIA = saude.dados?.leitura_ia_configurada ?? false;
  const [qr, setQr] = useState<Awaited<ReturnType<typeof api.lerQR>> | null>(null);
  const [lido, setLido] = useState<CupomLido | null>(null);
  const [cats, setCats] = useState<Record<number, string>>({});
  const [pagoCom, setPagoCom] = useState("");
  const [pontos, setPontos] = useState("");   // parte paga em pontos de fidelidade (não sai da conta)
  const [data, setData] = useState("");
  const [descricao, setDescricao] = useState("");
  const [soPrecos, setSoPrecos] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; texto: string } | null>(null);
  const [ocupado, setOcupado] = useState(false);
  const [confirmarPontos, setConfirmarPontos] = useState(false);   // pergunta antes de lançar sem crédito/pontos
  const [pagamentoDaNota, setPagamentoDaNota] = useState(false);   // o PDF da SEFAZ já trouxe a forma de pagamento

  async function enviarFoto(f: File | undefined) {
    if (!f) return;
    setMsg(null); setQr(null);
    try {
      const r = await api.lerQR(f);
      setQr(r);
      if (!r.notas.length) setMsg({ ok: false, texto: "Não achei QR de nota nesta imagem. Se for um pedido sem QR, me peça para ler a foto." });
    } catch (e) { setMsg({ ok: false, texto: (e as Error).message }); }
  }

  function mostrarCupom(r: CupomLido) {
    setLido(r);
    setCats(Object.fromEntries(r.cupom.itens.map((i) => [i.seq, i.categoria_sugerida ? String(i.categoria_sugerida) : ""])));
    setData(r.cupom.emissao ? r.cupom.emissao.slice(0, 10) : "");
    setDescricao(r.cupom.emitente.nome);
    setSoPrecos(!!r.despesa_parecida);   // a despesa já está no app: só os preços
    setConfirmarPontos(false);
    // O PDF novo da SEFAZ traz a forma de pagamento: já preenche 🎁 (crédito/pontos) e dispensa a pergunta.
    const det = r.pagamento_detectado;
    setPagamentoDaNota(!!det);
    setPontos(det && det.pago_pontos_centavos > 0 ? valorEdit(det.pago_pontos_centavos) : "");
    // "Pago com": a conta/cartão que você mais usa nesta loja (aprendida); dá para trocar.
    const p = r.pagamento_sugerido;
    setPagoCom(p?.cartao_id ? `cartao:${p.cartao_id}` : p?.conta_id ? `conta:${p.conta_id}` : "");
  }

  async function enviarPagina(f: File | undefined) {
    if (!f) return;
    setMsg(null); setLido(null);
    try { mostrarCupom(await api.lerCupom(f)); }
    catch (e) { setMsg({ ok: false, texto: (e as Error).message }); }
  }

  // Lê UM cupom (foto/PDF) escolhido de uma pasta (a tela guarda a última).
  async function lerDaPasta(pasta: string, nome: string) {
    setMsg(null); setLido(null);
    try { mostrarCupom(await api.lerCupomDaPasta(pasta, nome)); }
    catch (e) { setMsg({ ok: false, texto: (e as Error).message }); }
  }

  async function lancar() {
    if (!lido) return;
    if (!soPrecos && !pagoCom) return setMsg({ ok: false, texto: "Escolha a conta ou o cartão usado no pagamento." });
    // A página HTML da SEFAZ não mostra crédito da loja/pontos; só a pessoa sabe. Como a despesa do
    // cupom não deixa editar o valor depois, pergunta uma vez quando o campo 🎁 ficou vazio.
    // Exceção: o PDF novo da SEFAZ já traz a forma de pagamento → não precisa perguntar.
    if (!soPrecos && !pagamentoDaNota && !pontos.trim() && !confirmarPontos) { setConfirmarPontos(true); return; }
    const [tipo, id] = pagoCom.split(":");
    const pts = !soPrecos ? (paraCentavos(pontos) || 0) : 0;
    setOcupado(true);
    try {
      const r = await api.lancarCupom({
        cupom: lido.cupom, arquivo: lido.arquivo, data: data || null, descricao,
        conta_id: tipo === "conta" ? Number(id) : null, cartao_id: tipo === "cartao" ? Number(id) : null,
        categorias: Object.fromEntries(Object.entries(cats).filter(([, v]) => v).map(([k, v]) => [k, Number(v)])),
        pago_pontos_centavos: pts,
        so_precos: soPrecos,
      });
      setMsg({ ok: true, texto: r.so_precos
        ? `Preços registrados: ${r.itens} itens (${reais(r.valor_centavos)}). Nenhuma despesa foi criada.`
        : `Lançado: ${reais(r.valor_centavos)} em ${r.itens} itens${pts > 0 ? ` (${reais(pts)} pagos em pontos/crédito da loja, fora da conta)` : ""}. Veja em Transações.` });
      setLido(null); setQr(null); setConfirmarPontos(false); setPagamentoDaNota(false);
    } catch (e) { setMsg({ ok: false, texto: (e as Error).message }); }
    finally { setOcupado(false); }
  }

  /** Corrige um item na tela antes de salvar (OCR pode errar nome, quantidade ou valor). */
  function editarItem(seq: number, campo: Partial<CupomLido["cupom"]["itens"][number]>) {
    setLido((l) => l && { ...l, cupom: { ...l.cupom, itens: l.cupom.itens.map((i) => (i.seq === seq ? { ...i, ...campo } : i)) } });
  }

  /** Descarta uma linha que o leitor criou errada (ex.: pegou o VALOR TOTAL como item). */
  function removerItem(seq: number) {
    setLido((l) => l && { ...l, cupom: { ...l.cupom, itens: l.cupom.itens.filter((i) => i.seq !== seq) } });
    setCats((cs) => { const n = { ...cs }; delete n[seq]; return n; });
  }

  /** Acrescenta uma linha em branco para um item que o leitor não pegou (ex.: a última linha). */
  function adicionarItem() {
    setLido((l) => {
      if (!l) return l;
      const prox = l.cupom.itens.reduce((m, i) => Math.max(m, i.seq), 0) + 1;
      const novo = {
        seq: prox, descricao: "", codigo: null, quantidade_milesimos: 1000, unidade: "UN",
        preco_unitario_centavos: 0, valor_total_centavos: 0, desconto_centavos: 0,
        categoria_sugerida: null, nome_sugerido: null,
      };
      return { ...l, cupom: { ...l.cupom, itens: [...l.cupom.itens, novo] } };
    });
  }

  const c = lido?.cupom;
  // Conferência AO VIVO: recalcula enquanto o João corrige os itens.
  const somaItens = c ? c.itens.reduce((s, i) => s + i.valor_total_centavos - i.desconto_centavos, 0) : 0;
  // Desconto que vem só no total da nota (não está nos itens): é um abatimento da nota,
  // não é rateado nos itens — o preço real de cada produto fica intacto (bom p/ a aba Preços).
  const descItens = c ? c.itens.reduce((s, i) => s + i.desconto_centavos, 0) : 0;
  const descNota = c ? Math.max(c.desconto_centavos - descItens, 0) : 0;
  const confere = c ? somaItens - descNota === c.valor_pagar_centavos : false;
  const pontosCent = paraCentavos(pontos) || 0;          // parte paga em pontos de fidelidade
  const emDinheiro = somaItens - descNota - pontosCent;  // o que de fato sai da conta/cartão
  return (
    <>
      <header className="topo"><h1>Cupons</h1></header>

      <section className="passos">
        <div className="cartao-painel">
          <h3>1. Foto do cupom com QR</h3>
          <p className="suave">O app lê o QR e mostra o link da SEFAZ. Abra, resolva o captcha e,
            com os itens na tela, salve a nota: <b>Imprimir → Salvar em PDF</b> (ou <b>Ctrl+S</b>) e suba no passo 2.</p>
          <input type="file" accept="image/*" onChange={(e) => enviarFoto(e.target.files?.[0])} />
          {qr?.notas.map((n) => (
            <p key={n.chave}>Nota nº {n.numero} · {n.valida ? "chave válida" : "chave com erro"}{" "}
              {n.url_consulta && <a href={n.url_consulta} target="_blank" rel="noreferrer">Abrir na SEFAZ ↗</a>}</p>
          ))}
        </div>
        <div className="cartao-painel">
          <h3>2. Nota da SEFAZ: PDF, página (.html) ou pedido (.json)</h3>
          <p className="suave">Escolha o <b>PDF</b> da nota (opção "Imprimir em PDF" da SEFAZ — já vem com a
            <b> forma de pagamento</b>), a página salva em .html, ou o .json que o Claude gerou de um pedido sem QR.</p>
          <input type="file" accept=".pdf,.html,.htm,.json" onChange={(e) => enviarPagina(e.target.files?.[0])} />
        </div>
        <div className="cartao-painel">
          <h3>📷 Cupom sem QR (foto ou PDF)</h3>
          <p className="suave">Cupom de supermercado ou pedido sem QR: mande a foto (.jpg/.png) ou o PDF. O app lê os
            itens e você confere/corrige antes de salvar.</p>
          <input type="file" accept="image/*,.pdf" onChange={(e) => enviarPagina(e.target.files?.[0])} />
          <SeletorPasta chave="cupom-foto-pasta" extensoes={[".jpg", ".jpeg", ".png", ".webp", ".bmp", ".pdf"]}
            rotulo="📁 Ou leia de uma pasta" ocupado={ocupado} aoEscolher={lerDaPasta} />
          {leituraIA
            ? <p className="suave"><small>🤖 <b>Leitura por IA ligada.</b> A foto é lida pelo modelo (nome e valores),
              bom para cupom grande. Cada leitura usa a sua chave Anthropic.</small></p>
            : <p className="suave"><small>Primeira vez? Rode uma vez <code>scripts\ler_cupom_por_foto.bat</code> para ligar a
              leitura por foto (grátis e offline). Para cupom grande, dá para ligar a leitura por IA no <code>.env</code>.</small></p>}
        </div>
      </section>

      {msg && <p className={msg.ok ? "aviso-ok" : "erro"}>{msg.texto}</p>}

      {c && lido && (
        <section className="cartao-painel espaco">
          <h3>{c.emitente.nome || "Estabelecimento"}</h3>
          <small>{c.emitente.cnpj && `CNPJ ${c.emitente.cnpj} · `}{c.numero && `Nota ${c.numero} · `}
            {c.emissao && dataBR(c.emissao.slice(0, 10))}</small>
          {lido.ja_lancado && <p className="erro">Este cupom já foi {lido.ja_lancado.so_precos ? "registrado (só preços)" : "lançado"}
            {lido.ja_lancado.data ? ` em ${dataBR(lido.ja_lancado.data)}` : ""}.</p>}
          <p className={confere ? "aviso-ok" : "erro"}>
            {confere
              ? (descNota > 0
                  ? `✓ Itens ${reais(somaItens)} − desconto da nota ${reais(descNota)} = total a pagar ${reais(c.valor_pagar_centavos)}`
                  : `✓ Itens conferem com o total: ${reais(c.valor_pagar_centavos)}`)
              : `Atenção: itens ${reais(somaItens)}${descNota > 0 ? ` − desconto da nota ${reais(descNota)}` : ""} dão ${reais(somaItens - descNota)}, mas o cupom diz ${reais(c.valor_pagar_centavos)} (diferença de ${reais(Math.abs(somaItens - descNota - c.valor_pagar_centavos))}).`}
          </p>
          {descNota > 0 && <p className="dica"><small>O desconto de <b>{reais(descNota)}</b> veio só no total da nota.
            Não é rateado nos itens — o preço real de cada produto fica intacto (bom para a aba Preços) e o desconto
            entra como abatimento da nota, igual a pontos/crédito.</small></p>}
          {c.origem === "foto" && <p className="dica">Li o cupom por foto. Confira os itens abaixo e
            <b> corrija o que o leitor errou</b> (nome, quantidade ou valor) antes de salvar. Se ele criar
            uma linha errada (como o próprio total), use o <b>🗑</b> no fim da linha para descartá-la.</p>}
          {c.origem === "ia" && <p className="dica">🤖 Li o cupom por IA. Os valores costumam vir certos, mas
            <b> confira os nomes e os preços</b> antes de salvar; ajuste o que precisar e use o <b>🗑</b> para
            descartar uma linha. O código de barras ajuda o app a lembrar o nome na próxima compra.</p>}
          <fieldset className="modo-cupom">
            <label className="chave"><input type="radio" checked={!soPrecos} onChange={() => setSoPrecos(false)} />
              <span><b>Lançar como despesa</b> · compra nova, ainda não está no app</span></label>
            <label className="chave"><input type="radio" checked={soPrecos} onChange={() => setSoPrecos(true)} />
              <span><b>Só registrar os preços</b> · a despesa já está no app (ex.: veio do Mobills)</span></label>
            {lido.despesa_parecida && (
              <p className="dica">Achei no app <b>{lido.despesa_parecida.descricao}</b> de {reais(lido.despesa_parecida.valor_centavos)} em{" "}
                {dataBR(lido.despesa_parecida.data)}{lido.despesa_parecida.onde ? ` (${lido.despesa_parecida.onde})` : ""}.
                Por isso sugeri só registrar os preços, para não contar a compra duas vezes.</p>
            )}
          </fieldset>
          {!soPrecos && <div className="form destaque">
            {lido.pagamento_detectado && (
              <p className="aviso-ok">🧾 Forma de pagamento lida da nota:{" "}
                {lido.pagamento_detectado.linhas.map((l, n) => (
                  <span key={l.codigo + n}>{n > 0 && " + "}<b>{l.descricao}</b> {reais(l.valor_centavos)}
                    {l.grupo === "pontos" && " (crédito/pontos — redutor)"}</span>
                ))}. Já preenchi abaixo; confira a conta/cartão e ajuste se precisar.</p>
            )}
            <label>💳 Pago com <small>{lido.pagamento_detectado
              ? "(a nota diz o tipo; escolha a conta/cartão de verdade)"
              : "(a página da SEFAZ não informa a forma de pagamento)"}</small>
              <select value={pagoCom} onChange={(e) => setPagoCom(e.target.value)}>
                <option value="">Escolha a conta ou o cartão…</option>
                <optgroup label="Contas (débito, Pix, dinheiro)">
                  {contas.dados?.filter((x) => x.ativa).map((x) => <option key={x.id} value={`conta:${x.id}`}>{x.nome}</option>)}
                </optgroup>
                <optgroup label="Cartões de crédito">
                  {cartoes.dados?.filter((x) => x.ativo).map((x) => <option key={x.id} value={`cartao:${x.id}`}>{x.nome} · final {x.final}</option>)}
                </optgroup>
              </select></label>
            {cartoes.dados?.length === 0 && <p className="suave">Nenhum cartão cadastrado ainda. <Link to="/cartoes">Cadastrar cartão de crédito</Link></p>}
            <label>🎁 Pago em pontos ou crédito da loja <small>(Stix, crédito loja, vale — não sai da conta; opcional)</small>
              <input className="cel-num" inputMode="decimal" placeholder="0,00"
                value={pontos} onChange={(e) => { setPontos(e.target.value); setConfirmarPontos(false); }} /></label>
            {pontosCent > 0 && (
              <p className={emDinheiro > 0 ? "dica" : "erro"}>
                {emDinheiro > 0
                  ? <>Vai sair da conta <b>{reais(emDinheiro)}</b> + <b>{reais(pontosCent)}</b> em pontos/crédito
                      = {reais(somaItens - descNota)} a pagar. A despesa lançada será <b>{reais(emDinheiro)}</b> (os pontos/crédito entram como redutor, igual ao cashback).</>
                  : <>Os pontos/crédito ({reais(pontosCent)}) não podem cobrir o cupom inteiro ({reais(somaItens - descNota)}): precisa sobrar algum valor em dinheiro.</>}
              </p>
            )}
          </div>}
          <table className="tabela cupom-itens">
            <thead><tr><th>Item</th><th>Qtde.</th><th>Un.</th><th>Unit.</th><th>Total</th><th>Categoria</th><th aria-label="Descartar"></th></tr></thead>
            <tbody>
              {c.itens.map((i) => (
                <tr key={`${lido.arquivo}-${i.seq}`}>
                  <td><input className="cel-nome" value={i.descricao}
                    onChange={(e) => editarItem(i.seq, { descricao: e.target.value })} />
                    {i.codigo && <small> cód. {i.codigo}</small>}
                    {i.nome_sugerido && i.nome_sugerido !== i.descricao && (
                      <button type="button" className="nome-usual" title="Usar o nome que você já usou para este código"
                        onClick={() => editarItem(i.seq, { descricao: i.nome_sugerido!, nome_sugerido: null })}>
                        ✨ usar "{i.nome_sugerido}"</button>
                    )}</td>
                  <td><input className="cel-num" type="number" step="0.001" min="0"
                    defaultValue={i.quantidade_milesimos / 1000}
                    onChange={(e) => editarItem(i.seq, { quantidade_milesimos: Math.round(Number(e.target.value) * 1000) })} /></td>
                  <td><select value={i.unidade} onChange={(e) => editarItem(i.seq, { unidade: e.target.value })}>
                    <option>UN</option><option>KG</option></select></td>
                  <td><input className="cel-num" defaultValue={valorEdit(i.preco_unitario_centavos)}
                    onChange={(e) => { const v = paraCentavos(e.target.value); if (v !== null) editarItem(i.seq, { preco_unitario_centavos: v }); }} /></td>
                  <td><input className="cel-num" defaultValue={valorEdit(i.valor_total_centavos)}
                    onChange={(e) => { const v = paraCentavos(e.target.value); if (v !== null) editarItem(i.seq, { valor_total_centavos: v }); }} />
                    {i.desconto_centavos > 0 && (
                      <small className="liquido-cupom" title="O valor cheio menos o desconto do cupom. É este líquido que entra na despesa.">
                        −{reais(i.desconto_centavos)} desc. → <b>{reais(i.valor_total_centavos - i.desconto_centavos)}</b></small>
                    )}</td>
                  <td><Categorias lista={categorias.dados ?? []} valor={cats[i.seq] ?? ""}
                    aoMudar={(v) => setCats({ ...cats, [i.seq]: v })} /></td>
                  <td><button type="button" className="lixo-linha" title="Descartar esta linha"
                    aria-label={`Descartar ${i.descricao || "linha"}`} onClick={() => removerItem(i.seq)}>🗑</button></td>
                </tr>
              ))}
            </tbody>
          </table>
          <button type="button" className="add-item" onClick={adicionarItem}>
            ➕ Adicionar item
          </button>
          {!confere && somaItens < c.valor_pagar_centavos && (
            <p className="dica">Faltam {reais(c.valor_pagar_centavos - somaItens)} para bater com o total do cupom.
              Se o leitor deixou passar uma linha, use <b>➕ Adicionar item</b> e preencha nome, valor e categoria.</p>
          )}
          <div className="form espaco">
            <div className="duas">
              <label>Data<input type="date" value={data} onChange={(e) => setData(e.target.value)} /></label>
              <label>Descrição<input value={descricao} onChange={(e) => setDescricao(e.target.value)} /></label>
            </div>
            <p className="suave">Item sem categoria recebe a categoria mais usada neste cupom.</p>
            {confirmarPontos ? (
              <div className="confirma-pontos">
                <p>🎁 <b>Pagou parte com pontos de fidelidade ou crédito da loja?</b> A SEFAZ não mostra isso na nota, e depois de lançar o valor do cupom <b>não pode ser alterado</b>. Se sim, volte e preencha o campo "Pago em pontos ou crédito da loja".</p>
                <footer>
                  <button type="button" onClick={() => setConfirmarPontos(false)}>Voltar e preencher</button>
                  <button type="button" className="primario" disabled={ocupado} onClick={lancar}>Paguei tudo em dinheiro/cartão — lançar</button>
                </footer>
              </div>
            ) : (
              <footer><button onClick={() => setLido(null)}>Descartar</button>
                <button className="primario" disabled={ocupado || !!lido.ja_lancado} onClick={lancar}>{soPrecos ? "Registrar preços" : "Lançar cupom"}</button></footer>
            )}
          </div>
        </section>
      )}
    </>
  );
}

function Categorias({ lista, valor, aoMudar }: { lista: Categoria[]; valor: string; aoMudar: (v: string) => void }) {
  const maes = lista.filter((c) => c.pai_id === null && c.tipo === "despesa");
  return (
    <select value={valor} onChange={(e) => aoMudar(e.target.value)}>
      <option value="">—</option>
      {maes.map((m) => (
        <optgroup key={m.id} label={m.nome}>
          <option value={m.id}>{m.nome} (geral)</option>
          {lista.filter((c) => c.pai_id === m.id).map((c) => <option key={c.id} value={c.id}>{c.nome}</option>)}
        </optgroup>
      ))}
    </select>
  );
}
