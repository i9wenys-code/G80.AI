import { useMemo, useRef, useState } from 'react'
import mammoth from 'mammoth'
import { BookOpen, FileText, Upload, X, ScanText, ListTree, Users, Sparkles, ShieldCheck, FileSearch } from 'lucide-react'
import StoryAnalysis from './StoryAnalysis'
import ScriptStudio from './ScriptStudio'
import { RuntimeMode } from './api'

type Chapter = { title: string; start: number; text: string }
const chapterPattern = /^(第[零〇一二三四五六七八九十百千万两\d]+[章节回卷部篇集].*)$/gm

function splitChapters(text: string): Chapter[] {
  const matches = [...text.matchAll(chapterPattern)]
  if (!matches.length) return [{ title: '全文', start: 0, text }]
  return matches.map((m, i) => {
    const start = m.index ?? 0
    const next = matches[i + 1]?.index ?? text.length
    return { title: m[1].trim(), start, text: text.slice(start, next).trim() }
  })
}

export default function StoryStudio() {
  const inputRef = useRef<HTMLInputElement>(null)
  const [fileName, setFileName] = useState('')
  const [content, setContent] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [activeChapter, setActiveChapter] = useState(0)
  const [tab, setTab] = useState<'overview'|'chapters'|'analysis'|'script'>('overview')
  const [analysisMode, setAnalysisMode] = useState<RuntimeMode>('local')
  const [autoRun, setAutoRun] = useState(0)

  const chapters = useMemo(() => splitChapters(content), [content])
  const words = content.replace(/\s/g, '').length
  const paragraphs = content.split(/\n\s*\n/).filter(x => x.trim()).length
  const preview = chapters[activeChapter]?.text || ''

  async function loadFile(file?: File) {
    if (!file) return
    setError('')
    const ext = file.name.toLowerCase().split('.').pop()
    if (!['txt','md','docx'].includes(ext || '')) {
      setError('目前支持 TXT、MD、DOCX 文件。')
      return
    }
    setBusy(true)
    try {
      let text = ''
      if (ext === 'docx') {
        const result = await mammoth.extractRawText({ arrayBuffer: await file.arrayBuffer() })
        text = result.value
      } else {
        text = await file.text()
        if (text.includes('\uFFFD')) {
          try { text = new TextDecoder('gb18030').decode(await file.arrayBuffer()) } catch { /* keep browser decoding */ }
        }
      }
      if (!text.trim()) throw new Error('文件中没有可读取的正文内容。')
      setFileName(file.name)
      setContent(text.replace(/\r\n/g, '\n'))
      setActiveChapter(0)
      setTab('overview')
    } catch (e) {
      setError(e instanceof Error ? e.message : '文件读取失败。')
    } finally { setBusy(false) }
  }

  function clearFile() {
    setFileName(''); setContent(''); setError('')
    if (inputRef.current) inputRef.current.value = ''
  }

  return <div className="page story-page">
    <div className="page-title"><div><div className="eyebrow">STORY DEVELOPMENT</div><h1>小说与剧本策划</h1><p>导入原著文本，先完成内容读取和章节梳理，再进入 AI 故事分析与剧本改编。</p></div><div className="story-local-badge"><ShieldCheck size={15}/> 文件在本机浏览器内解析</div></div>
    {!content&&<div className="panel" style={{padding:18,marginBottom:16,display:'flex',alignItems:'center',justifyContent:'space-between',gap:16}}><div><b>继续编辑已保存草稿</b><p style={{margin:'6px 0 0'}}>已保存到本机的草稿不需要重新导入原文；打开后会恢复当前项目上次编辑的已保存版本。</p></div><button className="primary-button" onClick={()=>setTab('script')}>打开已保存草稿</button>{tab==='script'&&<button className="outline-button" onClick={()=>setTab('overview')}>导入原文</button>}</div>}
    {!content ? <div className="story-upload-layout" style={tab==='script'?{display:'none'}:undefined}>
      <div className="story-upload-card" onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();loadFile(e.dataTransfer.files[0])}}>
        <div className="upload-icon"><Upload size={27}/></div><h2>导入小说或剧本文档</h2><p>将 TXT、DOCX 或 MD 文件拖到这里，也可以点击选择文件</p>
        <button className="primary-button" onClick={()=>inputRef.current?.click()} disabled={busy}>{busy?'正在读取…':<><Upload size={15}/> 选择本地文件</>}</button>
        <input ref={inputRef} type="file" accept=".txt,.md,.docx,text/plain,text/markdown,application/vnd.openxmlformats-officedocument.wordprocessingml.document" hidden onChange={e=>loadFile(e.target.files?.[0])}/>
        <div className="supported-formats"><span>支持格式</span><b>TXT</b><b>DOCX</b><b>MD</b><i>建议单文件不超过 30 MB</i></div>
      </div>
      <div className="story-side-help"><div className="help-title"><Sparkles size={16}/> 导入后可以做什么</div>{[['01','文本解析','读取正文并统计字数、段落'],['02','章节识别','识别常见“第X章 / 第X集”标题'],['03','故事分析','后续接入模型提取人物、冲突和故事线'],['04','剧本改编','将故事内容转为短剧分集和场次']].map(x=><div className="help-step" key={x[0]}><b>{x[0]}</b><div><strong>{x[1]}</strong><span>{x[2]}</span></div></div>)}</div>
    </div> : <>
      <div className="story-filebar"><div className="file-badge"><FileText size={18}/></div><div className="file-info"><b>{fileName}</b><span>本地读取完成 · 尚未上传至任何模型服务</span></div><button className="outline-button" onClick={()=>inputRef.current?.click()}><Upload size={14}/> 更换文件</button><button className="icon-button" title="移除文件" onClick={clearFile}><X size={17}/></button><input ref={inputRef} type="file" accept=".txt,.md,.docx" hidden onChange={e=>loadFile(e.target.files?.[0])}/></div>
      <div className="story-stats"><div><span>正文字符数</span><b>{words.toLocaleString()}</b></div><div><span>识别章节</span><b>{chapters.length}</b></div><div><span>段落数量</span><b>{paragraphs.toLocaleString()}</b></div><div><span>文件状态</span><b className="green-text">已读取</b></div></div>
      <div className="story-tabs"><button className={tab==='overview'?'active':''} onClick={()=>setTab('overview')}>内容预览</button><button className={tab==='chapters'?'active':''} onClick={()=>setTab('chapters')}>章节结构 <em>{chapters.length}</em></button><button className={tab==='analysis'?'active':''} onClick={()=>setTab('analysis')}>人物与故事分析</button><button className={tab==='script'?'active':''} onClick={()=>setTab('script')}>剧本生成</button></div>
      {tab==='overview' && <div className="story-preview panel"><div className="preview-head"><div><h3><FileSearch size={16}/> 正文预览</h3><p>展示本地解析出的文本内容</p></div><span>只读预览</span></div><pre>{content.slice(0,12000)}{content.length>12000?'\\n\\n……预览已截断，原始文本仍保留在当前页面状态中。':''}</pre></div>}
      {tab==='chapters' && <div className="chapter-layout"><div className="chapter-list panel"><h3><ListTree size={16}/> 章节目录</h3>{chapters.map((c,i)=><button className={activeChapter===i?'selected':''} key={`${c.start}-${i}`} onClick={()=>setActiveChapter(i)}><span>{String(i+1).padStart(2,'0')}</span>{c.title}</button>)}</div><div className="chapter-content panel"><h3>{chapters[activeChapter]?.title}</h3><pre>{preview.slice(0,10000)}</pre></div></div>}
      <div hidden={tab!=='analysis'}><StoryAnalysis text={content} mode={analysisMode} onModeChange={setAnalysisMode} autoRun={autoRun}/></div>
    </>}
    <div hidden={tab!=='script'}><ScriptStudio text={content} fileName={fileName} mode={analysisMode}/></div>
    {content&&<div className="story-next-step"><div><b>{tab==='script'?'下一步：核对、保存剧本草稿':'故事分析与剧本改编'}</b><span>{tab==='script'?'生成后点击编辑区顶部的“核对草稿”和“保存草稿”，确认内容后再进入分集与分镜。':'先分析人物与故事，再进入剧本生成；正文可在本机模型中处理。'}</span></div>{tab!=='script'&&<button className="primary-button" onClick={()=>setTab('script')}><Sparkles size={15}/> 前往剧本生成</button>}</div>}
    {error && <div className="story-error">{error}</div>}
  </div>
}
