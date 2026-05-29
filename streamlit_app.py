"""Streamlit エントリーポイント（仕訳自動生成システム）

起動:
  streamlit run streamlit_app.py
"""
from __future__ import annotations
import base64
import html as _html
from datetime import datetime, date

import pandas as pd
import streamlit as st

from app.config import Settings, UPLOAD_DIR, OUTPUT_DIR
from app.ingest import ingest_file, preview_png_bytes
from app.journal_engine import generate_journals
from app.client_master import (
    list_clients, upsert_client, delete_client, count_journals, import_journals_csv,
)
from app.models import ClientMaster, JournalEntry, TaxCategory, DocType
from app.output import write_journal_csv
from app.keeper_format import import_keeper_journal, write_keeper_journal


st.set_page_config(page_title="仕訳自動生成システム", page_icon="🧾", layout="wide")


# === セッション状態 ===
if "settings" not in st.session_state:
    st.session_state.settings = Settings.load()
if "journals" not in st.session_state:
    st.session_state.journals = []          # list[JournalEntry]
if "txns" not in st.session_state:
    st.session_state.txns = []              # list[ExtractedTransaction]（読取結果表示用）
if "selected_client" not in st.session_state:
    st.session_state.selected_client = None


from app.config import GEMINI_MODELS, GEMINI_KEY_URL


def sidebar():
    s = st.session_state.settings
    st.sidebar.markdown("### ⚙️ 設定")
    mode = st.sidebar.radio(
        "動作モード", options=["fixture", "api"],
        index=0 if s.extraction_mode == "fixture" else 1,
        format_func=lambda x: "🧪 サンプル体験（キー不要）" if x == "fixture"
                              else "🤖 AIで読む（要Geminiキー）",
        help="サンプル体験＝同梱データで動作確認（無料・キー不要）。"
             "AIで読む＝自分のGeminiキーで実際の証憑を読み取り。",
    )
    s.extraction_mode = mode
    if mode == "api":
        s.api_key = st.sidebar.text_input(
            "Gemini APIキー", value=s.api_key, type="password", placeholder="AIza…",
            help="ご自身のGoogle Gemini APIキーを入力してください。",
        )
        st.sidebar.caption(f"🔑 無料キーの取得は [Google AI Studio]({GEMINI_KEY_URL}) から（無料枠あり）")
        idx = GEMINI_MODELS.index(s.model) if s.model in GEMINI_MODELS else 0
        s.model = st.sidebar.selectbox("モデル", GEMINI_MODELS, index=idx)
        if not s.api_key:
            st.sidebar.warning("APIキーを入力すると、実際の証憑をAIで読み取れます。")

    st.sidebar.markdown("---")
    clients = list_clients()
    options = ["（顧問先未選択）"] + [f"{c.client_id}：{c.name}" for c in clients]
    sel = st.sidebar.selectbox("顧問先", range(len(options)), format_func=lambda i: options[i])
    st.session_state.selected_client = None if sel == 0 else clients[sel - 1]

    from app.cost_tracker import monthly_summary
    summary = monthly_summary()
    st.sidebar.markdown("---")
    st.sidebar.markdown("### 📊 今回の処理")
    st.sidebar.metric("処理件数", f"{summary['images']} 件")
    st.sidebar.caption("Geminiの無料枠を利用（コスト¥0想定）")


# ---------------- タブ1：仕訳生成 ----------------
def _run_demo():
    """同梱サンプルで一気にデモ（クラウドでアップロード不要に）"""
    from app.config import DATA_DIR
    from app.client_master import count_journals
    samples = DATA_DIR / "samples"
    s = st.session_state.settings
    s.extraction_mode = "fixture"  # サンプルはfixtureで読める（API不要）

    upsert_client(ClientMaster(client_id="DEMO", name="デモ顧問先", entity_type="法人"))
    if count_journals("DEMO") == 0:  # 学習用の過去仕訳（重複取込を防止）
        jp = samples / "journal_past.csv"
        if jp.exists():
            import_journals_csv("DEMO", jp)
    client = ClientMaster(client_id="DEMO", name="デモ顧問先", entity_type="法人")

    all_txns = []
    rdir = samples / "receipts"
    if rdir.exists():
        for img in sorted(rdir.glob("*.png")):
            try:
                all_txns.extend(ingest_file(img, s))
            except Exception:
                pass
    for name in ["card_statement.csv", "bank_statement.csv"]:
        p = samples / name
        if p.exists():
            try:
                all_txns.extend(ingest_file(p, s))
            except Exception:
                pass

    journals = generate_journals(all_txns, client)
    for j in journals:
        p = rdir / j.source_ref
        if p.exists():
            j.source_image_path = str(p)
    st.session_state.journals = journals
    st.session_state.txns = all_txns
    st.session_state.selected_client = client


def tab_generate():
    s = st.session_state.settings

    st.info("初めての方へ：下の「📂 同梱サンプルで試す」を押すと、サンプル証憑で仕訳生成までを体験できます。")
    if st.button("📂 同梱サンプルで試す（アップロード不要）", use_container_width=True):
        _run_demo()
        st.success("✅ サンプルで仕訳を生成しました →「📊 仕訳確認・出力」タブをご覧ください")

    st.markdown("---")
    st.markdown("### 1. 証憑をアップロード")
    st.caption("領収書・請求書（画像/PDF）、銀行明細・カード明細（CSV）をまとめて投入できます。")

    files = st.file_uploader(
        "証憑ファイル（複数可）",
        type=["pdf", "jpg", "jpeg", "png", "webp", "bmp", "csv"],
        accept_multiple_files=True,
    )

    if s.extraction_mode == "api" and not s.api_key:
        st.error("⚠️ 「AIで読む」モードですが、Gemini APIキーが未設定です。サイドバーから入力してください"
                 "（無料キーは Google AI Studio で取得できます）。")
        return

    client = st.session_state.selected_client
    if client is None:
        st.warning("⚠️ サイドバーで顧問先を選択すると、過去仕訳から科目・税区分を自動補完します。")

    IMAGE_SUFFIXES = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".bmp"}
    if st.button("▶️ 仕訳を生成", type="primary", use_container_width=True, disabled=not files):
        all_txns = []
        saved_paths = {}  # source_file(ファイル名) → 保存パス（画像/PDFのみ）
        prog = st.progress(0.0, text="証憑を読み取り中...")
        for i, f in enumerate(files, 1):
            tmp = UPLOAD_DIR / f"{datetime.now().strftime('%H%M%S')}_{f.name}"
            tmp.write_bytes(f.getvalue())
            from pathlib import Path as _P
            if _P(f.name).suffix.lower() in IMAGE_SUFFIXES:
                # ingest側は保存先パスのファイル名(tmp.name)をsource_refにするのでそれをキーにする
                saved_paths[tmp.name] = str(tmp)
            try:
                txns = ingest_file(tmp, s)
                all_txns.extend(txns)
            except Exception as e:
                msg = str(e)
                if any(k in msg for k in ("503", "UNAVAILABLE", "overload", "429", "RESOURCE_EXHAUSTED")):
                    st.warning(f"⏳ {f.name}：Geminiが一時的に混雑しています。少し待って再実行するか、"
                               f"サイドバーで別モデル（gemini-2.5-flash 等）に切り替えてお試しください。")
                else:
                    st.warning(f"{f.name} の読み取り失敗: {e}")
            prog.progress(i / len(files), text=f"読み取り中 {i}/{len(files)}")
        prog.empty()

        if not all_txns:
            st.error("取引を抽出できませんでした。")
            return

        journals = generate_journals(all_txns, client)
        # 証憑画像パスを仕訳に紐づける
        for j in journals:
            if j.source_ref in saved_paths:
                j.source_image_path = saved_paths[j.source_ref]
        st.session_state.journals = journals
        st.session_state.txns = all_txns  # 読取結果（税率内訳）の表示用に保持
        review = sum(1 for j in journals if j.needs_review)
        st.success(f"✅ {len(journals)} 件の仕訳を生成しました（うち要確認 {review} 件）→「仕訳確認・出力」タブへ")


def _img_data_uri(path) -> str | None:
    png = preview_png_bytes(path) if path else None
    if not png:
        return None
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _detail_card_html(j: JournalEntry, txn, client_name: str) -> str:
    """添付のKeeper証憑確認画面に寄せた詳細カードHTML"""
    rate = {10: {"incl": 0, "tax": 0}, 8: {"incl": 0, "tax": 0}}
    if txn:
        for tb in txn.tax_breakdown:
            r = int(tb.rate_percent)
            d = rate.setdefault(r, {"incl": 0, "tax": 0})
            d["tax"] += tb.tax_amount or 0
            d["incl"] += (tb.taxable_amount or 0) + (tb.tax_amount or 0)

    def y(v):
        return f"¥{v:,}" if v else "—"

    esc = _html.escape
    reg = esc(j.registration_number or "（なし）")
    has_reg = "☑ 適格請求書" if j.registration_number else "☐ 適格請求書"
    date_s = j.txn_date.isoformat() if j.txn_date else "—"

    img_uri = _img_data_uri(j.source_image_path)
    if img_uri:
        img_html = (f'<img src="{img_uri}" style="max-width:100%;border:1px solid #ddd;'
                    f'border-radius:4px;"/>'
                    f'<div style="font-size:11px;color:#888;margin-top:4px;">{esc(j.source_ref)}</div>')
    else:
        img_html = (f'<div style="padding:40px 12px;background:#f5f5f5;color:#999;text-align:center;'
                    f'border:1px dashed #ccc;border-radius:4px;">📄 画像なし<br>'
                    f'<span style="font-size:11px;">（CSV由来：{esc(j.source_ref)}）</span></div>')

    th = 'style="border:1px solid #d8dde3;padding:4px 8px;background:#f0f4f8;font-size:12px;text-align:center;"'
    td = 'style="border:1px solid #d8dde3;padding:4px 8px;font-size:13px;text-align:right;"'
    tdl = 'style="border:1px solid #d8dde3;padding:4px 8px;font-size:13px;text-align:left;"'

    readout = f"""
    <table style="border-collapse:collapse;width:100%;margin-bottom:10px;">
      <tr><th {th}>区分</th><th {th}>金額</th><th {th}>消費税</th></tr>
      <tr><td {tdl}>税込10%</td><td {td}>{y(rate[10]['incl'])}</td><td {td}>{y(rate[10]['tax'])}</td></tr>
      <tr><td {tdl}>税込8%(軽減)</td><td {td}>{y(rate[8]['incl'])}</td><td {td}>{y(rate[8]['tax'])}</td></tr>
      <tr><td {tdl}>現金支払</td><td {td}>¥{j.amount:,}</td><td {td}>—</td></tr>
    </table>
    """

    journal = f"""
    <table style="border-collapse:collapse;width:100%;">
      <tr>
        <th {th}>日付</th><th {th}>借方科目</th><th {th}>貸方科目</th>
        <th {th}>金額</th><th {th}>摘要</th>
      </tr>
      <tr>
        <td {td}>{date_s}</td>
        <td {tdl}>{esc(j.debit_account)}</td>
        <td {tdl}>{esc(j.credit_account)}</td>
        <td {td}>¥{j.amount:,}</td>
        <td {tdl}>{esc(j.description)}</td>
      </tr>
      <tr>
        <td {td}></td>
        <td {tdl}><span style="color:#777;font-size:11px;">{esc(j.tax_category.value)}</span></td>
        <td {td}></td>
        <td {td}><span style="color:#777;font-size:11px;">税 {y(rate[10]['tax']+rate[8]['tax'])}</span></td>
        <td {tdl}><span style="color:#777;font-size:11px;">{esc(j.counterparty or '')}</span></td>
      </tr>
    </table>
    """

    flag = ('<div style="background:#fff3cd;color:#856404;padding:6px 10px;border-radius:4px;'
            f'margin-top:8px;font-size:12px;">⚠ 要確認：{esc(j.review_reason or "内容をご確認ください")}</div>'
            if j.needs_review else
            '<div style="background:#d4edda;color:#155724;padding:6px 10px;border-radius:4px;'
            'margin-top:8px;font-size:12px;">✓ 自動判定OK</div>')

    html = f"""
    <div style="border:1px solid #cfd6dd;border-radius:8px;overflow:hidden;font-family:sans-serif;">
      <div style="background:#e8732c;color:white;padding:8px 14px;font-weight:bold;">詳細</div>
      <div style="padding:8px 14px;border-bottom:1px solid #eee;font-size:13px;color:#333;">
        読取日：{date_s}　|　顧問先：{esc(client_name)}　|　{has_reg}　登録番号：{reg}
      </div>
      <div style="display:flex;gap:16px;padding:14px;align-items:flex-start;">
        <div style="flex:5;">{img_html}</div>
        <div style="flex:7;">
          <div style="font-weight:bold;margin-bottom:4px;color:#2c3e50;">読取結果</div>
          {readout}
          <div style="font-weight:bold;margin:8px 0 4px;color:#2c3e50;">仕訳</div>
          {journal}
          {flag}
        </div>
      </div>
    </div>
    """
    # Markdownのコードブロック誤認を防ぐため各行の先頭空白を除去して連結
    return "".join(line.strip() for line in html.splitlines())


# ---------------- タブ2：仕訳確認・出力 ----------------
def tab_review():
    journals: list[JournalEntry] = st.session_state.journals
    if not journals:
        st.info("まだ仕訳がありません。「▶️ 仕訳生成」タブで証憑をアップロードして生成してください。")
        return

    review = sum(1 for j in journals if j.needs_review)
    total_amt = sum(j.amount for j in journals)
    c1, c2, c3 = st.columns(3)
    c1.metric("仕訳件数", len(journals))
    c2.metric("要確認", review)
    c3.metric("合計金額", f"¥{total_amt:,}")

    # ===== 詳細確認（画像 × 仕訳）=====
    st.markdown("### 🔍 証憑と仕訳を照合")
    st.caption("下の一覧から行をクリックすると、その仕訳の詳細（証憑画像・読取結果・仕訳）が表示されます。")

    # クリックで選択できる一覧
    list_df = pd.DataFrame([{
        "#": i + 1,
        "計上日": j.txn_date.isoformat() if j.txn_date else "",
        "取引先": j.counterparty or "（不明）",
        "金額": j.amount,
        "借方科目": j.debit_account,
        "税区分": j.tax_category.value,
        "状態": "⚠要確認" if j.needs_review else "OK",
        "元証憑": j.source_ref,
    } for i, j in enumerate(journals)])

    def _read_selected_rows(ev):
        """st.dataframe の選択結果から行インデックスのリストを堅牢に取り出す"""
        if ev is None:
            return []
        selection = getattr(ev, "selection", None)
        if selection is None and isinstance(ev, dict):
            selection = ev.get("selection")
        if selection is None:
            return []
        rows = getattr(selection, "rows", None)
        if rows is None and isinstance(selection, dict):
            rows = selection.get("rows")
        return list(rows) if rows else []

    sel = 0
    try:
        event = st.dataframe(
            list_df, use_container_width=True, hide_index=True,
            on_select="rerun", selection_mode="single-row",
            column_config={"金額": st.column_config.NumberColumn("金額", format="¥%d")},
            key="journal_list",
        )
        picked = _read_selected_rows(event)
        if picked:
            sel = int(picked[0])
    except TypeError:
        # 行選択未対応のStreamlitバージョン向けフォールバック
        labels = [f"#{i+1} {r['取引先']} ¥{r['金額']:,}" for i, r in list_df.iterrows()]
        sel = st.selectbox("仕訳を選択", range(len(journals)), format_func=lambda i: labels[i])

    sel = max(0, min(sel, len(journals) - 1))  # 行の増減後に範囲外にならないよう保護
    st.caption(f"選択中：#{sel + 1}（行をクリックすると切り替わります）")

    # 手動で行を増減（複合仕訳・分割用）
    def _clear_edit_keys():
        for kk in list(st.session_state.keys()):
            if kk.startswith("e_"):
                del st.session_state[kk]

    bcol1, bcol2, _ = st.columns([1.2, 1, 3])
    with bcol1:
        if st.button("➕ この仕訳を複製（分割用）", help="同じ内容の行を下に追加。金額・科目を直して手動で分割できます。"):
            st.session_state.journals.insert(sel + 1, journals[sel].model_copy(deep=True))
            _txns = st.session_state.get("txns") or []
            if sel < len(_txns):
                _txns.insert(sel + 1, _txns[sel])
                st.session_state.txns = _txns
            _clear_edit_keys()
            st.rerun()
    with bcol2:
        if st.button("🗑 この行を削除", disabled=len(journals) <= 1):
            st.session_state.journals.pop(sel)
            _txns = st.session_state.get("txns") or []
            if sel < len(_txns):
                _txns.pop(sel)
                st.session_state.txns = _txns
            _clear_edit_keys()
            st.rerun()

    j = journals[sel]
    txns = st.session_state.get("txns") or []
    txn = txns[sel] if sel < len(txns) else None
    client_name = st.session_state.selected_client.name if st.session_state.selected_client else "—"

    # --- 編集ウィジェットのキー（行ごとに保持）---
    tax_options = [t.value for t in TaxCategory]
    k = {n: f"e_{n}_{sel}" for n in
         ("debit", "dsub", "credit", "amount", "tax", "cp", "desc", "rev")}
    seeds = {
        k["debit"]: j.debit_account, k["dsub"]: j.debit_sub or "", k["credit"]: j.credit_account,
        k["amount"]: int(j.amount or 0), k["tax"]: j.tax_category.value,
        k["cp"]: j.counterparty or "", k["desc"]: j.description, k["rev"]: j.needs_review,
    }
    for key, dv in seeds.items():
        if key not in st.session_state:
            st.session_state[key] = dv
    # セッションの編集値をモデルへ反映（→カードが最新の内容を表示）
    j.debit_account = st.session_state[k["debit"]]
    j.debit_sub = st.session_state[k["dsub"]] or None
    j.credit_account = st.session_state[k["credit"]]
    j.amount = int(st.session_state[k["amount"]] or 0)
    try:
        j.tax_category = TaxCategory(st.session_state[k["tax"]])
    except ValueError:
        pass
    j.counterparty = st.session_state[k["cp"]] or None
    j.description = st.session_state[k["desc"]]
    j.needs_review = bool(st.session_state[k["rev"]])

    # --- 修正フォーム（表のすぐ下に配置：クリック→即編集）---
    st.markdown(f"#### ✏️ #{sel + 1} を修正")
    e1, e2, e3, e4 = st.columns(4)
    with e1:
        st.text_input("借方科目", key=k["debit"])
        st.text_input("借方補助", key=k["dsub"])
    with e2:
        st.text_input("貸方科目", key=k["credit"])
        st.number_input("金額", min_value=0, step=1, key=k["amount"])
    with e3:
        st.selectbox("税区分", tax_options, key=k["tax"])
        st.text_input("取引先", key=k["cp"])
    with e4:
        st.text_input("摘要", key=k["desc"])
        st.checkbox("要確認のまま残す", key=k["rev"])
    st.caption("※ 修正は自動保存され、下のカードと出力CSVに即反映されます。")

    # --- 詳細カード（画像で照合・参照用。編集は即反映）---
    card_html = _detail_card_html(j, txn, client_name)
    if hasattr(st, "html"):
        st.html(card_html)
    else:
        st.markdown(card_html, unsafe_allow_html=True)

    # ===== 一覧で一括編集 =====
    st.markdown("---")
    with st.expander("📋 仕訳を一覧で編集する（一括修正）", expanded=False):
        tax_options = [t.value for t in TaxCategory]
        rows = []
        for jj in journals:
            rows.append({
                "計上日": jj.txn_date.isoformat() if jj.txn_date else "",
                "借方科目": jj.debit_account,
                "借方補助": jj.debit_sub or "",
                "貸方科目": jj.credit_account,
                "金額": jj.amount,
                "税区分": jj.tax_category.value,
                "取引先": jj.counterparty or "",
                "摘要": jj.description,
                "要確認": jj.needs_review,
                "元証憑": jj.source_ref,
            })
        df = pd.DataFrame(rows)
        edited = st.data_editor(
            df, use_container_width=True, hide_index=True, height=400,
            column_config={
                "税区分": st.column_config.SelectboxColumn("税区分", options=tax_options),
                "金額": st.column_config.NumberColumn("金額", format="¥%d"),
                "要確認": st.column_config.CheckboxColumn("要確認"),
                "元証憑": st.column_config.TextColumn("元証憑", disabled=True),
            },
        )
        for i, jj in enumerate(journals):
            if i >= len(edited):
                break
            r = edited.iloc[i]
            jj.debit_account = str(r["借方科目"])
            jj.debit_sub = str(r["借方補助"]) or None
            jj.credit_account = str(r["貸方科目"])
            jj.amount = int(r["金額"]) if pd.notna(r["金額"]) else 0
            try:
                jj.tax_category = TaxCategory(str(r["税区分"]))
            except ValueError:
                pass
            jj.counterparty = str(r["取引先"]) or None
            jj.description = str(r["摘要"])
            jj.needs_review = bool(r["要確認"])

    # ===== エクスポート =====
    st.markdown("### エクスポート")
    col1, col2 = st.columns(2)
    with col1:
        if st.button("💾 仕訳CSV（汎用形式・UTF-8）", use_container_width=True):
            out = OUTPUT_DIR / f"journal_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
            write_journal_csv(journals, out)
            with open(out, "rb") as f:
                st.download_button("📥 汎用CSVをダウンロード", f.read(), file_name=out.name,
                                   mime="text/csv", use_container_width=True)
    with col2:
        if st.button("🧾 Keeper仕訳帳形式（Shift-JIS）", use_container_width=True):
            out = OUTPUT_DIR / f"keeper_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
            write_keeper_journal(journals, out)
            with open(out, "rb") as f:
                st.download_button("📥 Keeper用CSVをダウンロード", f.read(), file_name=out.name,
                                   mime="text/csv", use_container_width=True)

    # ===== 学習に保存（使うほど精度が上がる）=====
    st.markdown("### 📚 学習に保存")
    client = st.session_state.selected_client
    if client is None:
        st.info("確認した仕訳を「学習」に保存すると、次回から同じ取引先の科目が自動で入ります。"
                "保存するにはサイドバーで顧問先を選択してください。")
    else:
        st.caption(f"確認・修正した仕訳を「{client.name}」の学習データに保存します（次回から自動補完）。")
        if st.button(f"📚 この {len(journals)} 件を「{client.name}」の学習に保存", use_container_width=True):
            from app.client_master import insert_journal_records
            records = [{
                "txn_date": j.txn_date.isoformat() if j.txn_date else None,
                "counterparty": j.counterparty,
                "amount": j.amount,
                "debit_code": j.debit_code, "debit_account": j.debit_account, "debit_sub": j.debit_sub,
                "credit_code": j.credit_code, "credit_account": j.credit_account, "credit_sub": j.credit_sub,
                "tax_code": j.tax_code, "tax_rate": j.tax_rate,
                "tax_category": j.tax_category.value, "partner_code": j.partner_code,
            } for j in journals if j.counterparty and j.debit_account
              and j.debit_account != "未確定（要確認）"]
            n = insert_journal_records(client.client_id, records)
            st.success(f"✅ {n} 件を学習に保存しました。次回から「{client.name}」の同じ取引先は自動補完されます。")


# ---------------- タブ3：顧問先管理 ----------------
def tab_clients():
    st.markdown("### 顧問先マスター管理")
    clients = list_clients()
    if clients:
        st.dataframe(pd.DataFrame([{
            "ID": c.client_id, "名称": c.name, "区分": c.entity_type,
            "備考": c.note or "", "過去仕訳件数": count_journals(c.client_id),
        } for c in clients]), use_container_width=True, hide_index=True)
    else:
        st.info("まだ顧問先が登録されていません。")

    with st.form("add_client"):
        st.markdown("#### ➕ 顧問先を追加・更新")
        cid = st.text_input("顧問先ID（例：A-001）")
        cname = st.text_input("顧問先名称")
        etype = st.radio("区分", ["法人", "個人"], horizontal=True)
        cnote = st.text_input("備考", placeholder="不動産所得、業種など")
        if st.form_submit_button("登録"):
            if cid and cname:
                upsert_client(ClientMaster(client_id=cid.strip(), name=cname.strip(),
                                           entity_type=etype, note=cnote or None))
                st.success(f"登録しました: {cid} - {cname}")
                st.rerun()
            else:
                st.warning("IDと名称は必須です")

    st.markdown("---")
    st.markdown("#### 📥 過去仕訳CSVをインポート（学習データ）")
    if clients:
        target = st.selectbox("対象顧問先", clients, format_func=lambda c: f"{c.client_id}：{c.name}")
        fmt = st.radio("CSV形式", ["Keeper仕訳帳", "汎用CSV"], horizontal=True,
                       help="Keeper仕訳帳=会計ソフトから出力した仕訳帳CSV（Shift-JIS・和暦）。"
                            "汎用CSV=日付/取引先/金額/借方科目… の列を持つCSV")
        jf = st.file_uploader("過去仕訳CSV", type=["csv"], key="journal_up")
        if jf and st.button("📥 取り込む"):
            tmp = UPLOAD_DIR / f"journal_{datetime.now().strftime('%H%M%S')}.csv"
            tmp.write_bytes(jf.getvalue())
            try:
                if fmt == "Keeper仕訳帳":
                    n = import_keeper_journal(target.client_id, tmp)
                else:
                    n = import_journals_csv(target.client_id, tmp)
                st.success(f"{n} 件取り込みました（科目コード・税コードも学習）")
                st.rerun()
            except Exception as e:
                st.error(f"取り込み失敗: {e}")

        st.markdown("---")
        del_t = st.selectbox("削除対象", clients, format_func=lambda c: f"{c.client_id}：{c.name}", key="del")
        if st.button("🗑️ この顧問先を削除", type="secondary"):
            delete_client(del_t.client_id)
            st.rerun()
    else:
        st.caption("先に顧問先を登録してください。")


# ---------------- タブ4：コスト ----------------
def tab_cost():
    from app.cost_tracker import monthly_summary, load_cost_log
    st.markdown("### 💰 API利用量・コスト履歴")
    summary = monthly_summary()
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("今月の処理件数", f"{summary['images']} 件")
    c2.metric("API呼出", summary["calls"])
    c3.metric("キャッシュヒット", summary["cache_hits"])
    c4.metric("推定コスト", f"¥{summary['jpy']:.2f}")
    df = load_cost_log()
    if df.empty:
        st.info("まだAPI利用履歴がありません（fixtureモードでは発生しません）。")
        return
    st.dataframe(df.sort_values("timestamp", ascending=False).head(200),
                 use_container_width=True, hide_index=True)


# ================= メイン =================
st.title("🧾 仕訳自動生成システム")
st.caption("税理士事務所（山賀先生）向け／証憑 → 仕訳 → 会計ソフト取込 を効率化")

sidebar()

t1, t2, t3, t4 = st.tabs(["▶️ 仕訳生成", "📊 仕訳確認・出力", "👥 顧問先管理", "💰 コスト履歴"])
with t1:
    tab_generate()
with t2:
    tab_review()
with t3:
    tab_clients()
with t4:
    tab_cost()
