import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, Check, Code2, Copy, Eye, EyeOff, KeyRound } from 'lucide-react'
import { api } from './api'
import apiGuide from '../../docs/API.md?raw'
import './ApiAccess.css'

const ENDPOINTS = [
  ['GET', '/health', '服务与队列状态'],
  ['GET', '/platforms', '平台能力与配置状态'],
  ['GET', '/accounts', '账号与最近登录状态'],
  ['POST', '/media', '上传封面、图片或视频'],
  ['GET', '/articles', '按文章、小绿书、视频筛选稿件'],
  ['POST', '/articles', '创建文章、小绿书或视频稿件'],
  ['GET', '/articles/{article_id}', '文章详情与发布记录'],
  ['PATCH', '/articles/{article_id}', '更新稿件内容与类型'],
  ['DELETE', '/articles/{article_id}', '删除文章及关联任务'],
  ['GET', '/articles/{article_id}/status', '文章与各平台发布状态'],
  ['POST', '/articles/{article_id}/publish', '提交异步发布任务'],
  ['GET', '/publish-tasks', '分页查询任务'],
  ['GET', '/publish-tasks/{task_id}', '任务进度与最终结果']
]

function defaultBaseUrl () {
  const origin = new URL(window.location.origin)
  if (import.meta.env.DEV) origin.port = '8021'
  return `${origin.origin}/api/v1`
}

function normalizeBaseUrl (value) {
  try {
    const url = new URL(value.trim())
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return null
    if (!url.pathname.replace(/\/+$/, '').endsWith('/api/v1')) return null
    return url.href.replace(/\/+$/, '')
  } catch {
    return null
  }
}

function integrationBrief (baseUrl, apiKey = '') {
  const origin = baseUrl.replace(/\/api\/v1$/, '')
  const guide = apiGuide
    .replaceAll('http://127.0.0.1:8021/api/v1', baseUrl)
    .replaceAll('http://127.0.0.1:8000/api/v1', baseUrl)
  return `# 墨流 MoFlow · AI 接入说明

请根据用户的具体要求，通过以下 HTTP API 管理文章、小绿书和视频稿件，提交发布或查询状态。

Base URL: ${baseUrl}
OpenAPI: ${origin}/openapi.json
Swagger UI: ${origin}/docs
Authorization: Bearer ${apiKey || '<MOFLOW_API_KEY>'}
${apiKey ? '以上为本次接入使用的调用密钥，请仅用于本次 API 调用。' : '调用密钥可在工作台的 API 接入页面显示或复制，也可从运行环境 MOFLOW_API_KEY 读取；不可用时先向用户获取，不要使用占位符发请求。'}

执行约定：
1. 先查询 /health、/platforms 和 /accounts，确认平台、内容类型及账号 ID。
2. 创建或更新稿件时明确 article_type：article=文章，image=小绿书（多图配文，旧称图文），video=视频。用户要求小绿书时必须选 image，平台仍用 wechat。公众号支持 article/image；长文中有配图仍用 article，不要仅凭有图片就选 image。调用方本机文件先上传 /media，再使用服务端返回的路径。
3. 公众号官方 API 文章需要 cover_url；原生小绿书需要 image 类型和官方 API 账号，并在 content_md 逐张引用图片，仅填 media_paths 无效。浏览器模式的 image 使用文章编辑器按图片在前、文字在后排版，不等同于原生 newspic。
4. 仅在用户要求发布或保存平台草稿时提交发布任务，按用户指定选择 draft 或 publish。内容类型由已有稿件决定，不在发布请求里填写 article_type。公众号官方 API 直发需发布权限，浏览器发表可能需要管理员扫码确认。
5. POST /articles/{article_id}/publish 返回 202 只表示受理。记录任务 ID，每 2 秒查询 /publish-tasks/{task_id}，直到 completed、partial 或 failed。
6. 相同发布请求的网络重试必须复用 Idempotency-Key 和请求体。不要自动设置 force: true；服务中断后先核对平台结果。
7. completed 可能只是保存草稿。向用户报告每个平台的实际 status、external_id 与错误。
8. 以下示例中的账号 ID、素材路径和稿件内容需要根据用户要求和查询结果替换。

${guide}`
}

async function copyText (text, failureMessage = '复制失败，请在下方说明中全选后复制') {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return
    } catch {
      // Older browsers and non-HTTPS LAN pages may require the legacy path.
    }
  }
  const previousFocus = document.activeElement
  const field = document.createElement('textarea')
  field.readOnly = true
  field.value = text
  field.style.cssText = 'position:fixed;top:0;left:-9999px;opacity:0'
  document.body.appendChild(field)
  try {
    field.select()
    if (!document.execCommand('copy')) throw new Error(failureMessage)
  } finally {
    field.remove()
    previousFocus?.focus()
  }
}

export default function ApiAccess ({ notify }) {
  const [info, setInfo] = useState(null)
  const [loadError, setLoadError] = useState('')
  const [switching, setSwitching] = useState(false)
  const switchingRef = useRef(false)
  const [baseUrl, setBaseUrl] = useState(defaultBaseUrl)
  const [apiKey, setApiKey] = useState('')
  const [keyVisible, setKeyVisible] = useState(false)
  const [loadingKey, setLoadingKey] = useState(false)
  const keyRequest = useRef(null)
  const [copied, setCopied] = useState(false)
  const resetTimer = useRef(null)
  const normalizedUrl = normalizeBaseUrl(baseUrl)
  const origin = normalizedUrl?.replace(/\/api\/v1$/, '')
  const brief = normalizedUrl ? integrationBrief(normalizedUrl) : ''

  useEffect(() => {
    let active = true
    api.integration()
      .then(result => { if (active) setInfo(result) })
      .catch(error => { if (active) setLoadError(error.message) })
    return () => { active = false; window.clearTimeout(resetTimer.current) }
  }, [])

  const resolveKey = () => {
    if (apiKey.trim()) return Promise.resolve(apiKey.trim())
    if (!keyRequest.current) {
      setLoadingKey(true)
      keyRequest.current = api.integrationKey()
        .then(result => {
          setApiKey(result.api_key)
          return result.api_key
        })
        .finally(() => {
          keyRequest.current = null
          setLoadingKey(false)
        })
    }
    return keyRequest.current
  }

  const toggleKeyVisibility = async () => {
    if (keyVisible) {
      setKeyVisible(false)
      return
    }
    try {
      await resolveKey()
      setKeyVisible(true)
    } catch (error) {
      notify(error.message || '读取密钥失败，请重试', 'error')
    }
  }

  const copyKey = async () => {
    try {
      const key = await resolveKey()
      await copyText(key, '复制失败，请先显示密钥后手动复制')
      notify('API 密钥已复制')
    } catch (error) {
      notify(error.message || '复制失败，请先显示密钥后手动复制', 'error')
    }
  }

  const copyBrief = async () => {
    if (!normalizedUrl) return
    try {
      const key = apiKey.trim() || (info?.enabled ? await resolveKey() : '')
      await copyText(integrationBrief(normalizedUrl, key))
      setCopied(true)
      notify('接入说明已复制，可直接粘贴给其他 AI')
      window.clearTimeout(resetTimer.current)
      resetTimer.current = window.setTimeout(() => setCopied(false), 2400)
    } catch (error) {
      notify(error.message || '复制失败，请在下方说明中全选后复制', 'error')
    }
  }

  const toggleApi = async () => {
    if (!info || switchingRef.current) return
    const enabled = !info.enabled
    switchingRef.current = true
    setSwitching(true)
    try {
      const result = await api.setIntegrationEnabled(enabled)
      setInfo({ enabled: result.enabled, base_path: result.base_path })
      if (result.api_key) setApiKey(result.api_key)
      setKeyVisible(false)
      setCopied(false)
      notify(result.enabled ? 'API 已启用，调用密钥已填入下方，可一键复制给 AI' : 'API 已关闭，外部请求将被拒绝')
    } catch (error) {
      notify(error.message || '切换失败，请重试', 'error')
    } finally {
      switchingRef.current = false
      setSwitching(false)
    }
  }

  return (
    <div className='page enter api-access-page'>
      <section className='api-access-hero'>
        <div className='api-access-heading'>
          <span className='eyebrow'>MOFLOW / API V1</span>
          <h2>让你的 AI，<br />接上内容发布。</h2>
          <p>创建文章、提交发布、追踪结果。把接入说明交给 AI，从这里开始协作。</p>
          <button className='button ink api-copy-main' onClick={copyBrief} disabled={!normalizedUrl || loadingKey || switching}>
            {copied ? <Check size={17} /> : <Copy size={17} />}
            {copied ? '已复制接入说明' : '一键复制给 AI'}
          </button>
          <small>包含接口地址、鉴权方式、公众号文章 / 小绿书示例与完整文档</small>
        </div>
        <div className='api-access-flow' aria-label='API 发布流程'>
          <Code2 size={27} aria-hidden='true' />
          <span>一份稿件，一条可追踪的流程</span>
          <ol>
            <li><b>01</b><div>创建内容<code>POST /articles</code></div></li>
            <li><b>02</b><div>提交发布<code>POST /articles/&#123;id&#125;/publish</code></div></li>
            <li><b>03</b><div>查询结果<code>GET /publish-tasks/&#123;task_id&#125;</code></div></li>
          </ol>
        </div>
      </section>

      <section className='api-access-card'>
        <header className='api-card-header'>
          <div><span className='eyebrow'>CONNECTION</span><h3>调用信息</h3></div>
          <div className='api-access-controls'>
            <span className={`api-enabled ${info ? (info.enabled ? 'on' : 'off') : ''}`} role='status'>
              <i aria-hidden='true' />{info ? (info.enabled ? '本机 API 已启用' : '本机 API 未启用') : (loadError ? '状态读取失败' : '正在读取状态…')}
            </span>
            <button
              type='button'
              className='api-access-switch'
              role='switch'
              aria-label='启用外部 API'
              aria-checked={Boolean(info?.enabled)}
              aria-busy={switching}
              disabled={!info || switching || loadingKey}
              onClick={toggleApi}
            ><span /></button>
          </div>
        </header>
        <p className='api-switch-note'>开关立即生效并自动保存，重启后保留。关闭 API 后，已提交的发布任务会继续执行。</p>
        <div className='api-connection-fields'>
          <label className='field'>
            <span>API 地址</span>
            <input type='url' aria-label='API 地址' aria-describedby='api-address-hint' value={baseUrl} onChange={event => { setBaseUrl(event.target.value); setCopied(false) }} aria-invalid={!normalizedUrl} spellCheck={false} />
            <small id='api-address-hint'>{normalizedUrl ? '默认为当前服务地址，可改为其他 AI 能访问的地址，保留 /api/v1 后缀。' : '请输入以 /api/v1 结尾的 HTTP 或 HTTPS 地址，不含查询参数和用户名密码。'}</small>
          </label>
          <div className='field api-key-field'>
            <label htmlFor='api-access-key'><KeyRound size={14} aria-hidden='true' /> API 密钥</label>
            <input id='api-access-key' type={keyVisible ? 'text' : 'password'} aria-describedby='api-key-hint' value={apiKey} onChange={event => { setApiKey(event.target.value); setCopied(false) }} placeholder={info?.enabled ? '已保存密钥，点击下方按钮显示或复制' : '启用 API 后自动生成密钥'} autoComplete='off' spellCheck={false} disabled={loadingKey || switching} />
            <div className='api-key-actions'>
              <button type='button' className='button ghost' onClick={toggleKeyVisibility} disabled={!info || loadingKey || switching} aria-pressed={keyVisible} aria-controls='api-access-key'>
                {keyVisible ? <EyeOff size={14} /> : <Eye size={14} />}{keyVisible ? '隐藏密钥' : '显示密钥'}
              </button>
              <button type='button' className='button ghost' onClick={copyKey} disabled={!info || loadingKey || switching}><Copy size={14} />复制密钥</button>
              {loadingKey && <span role='status'>正在读取密钥…</span>}
            </div>
            <small id='api-key-hint'>这是其他 AI 调用本系统的访问凭证。启用后自动保存，刷新后仍可显示或复制。</small>
            <small>一键复制给 AI 会自动带上密钥；手动填写其他密钥仅用于复制，不修改系统配置。</small>
          </div>
        </div>
        {info && !info.enabled && <div className='api-setup-note'>
          <p>打开上方开关即可启用 API，无需重启。</p>
          <span>首次启用时自动生成并保存调用密钥；已有密钥会继续沿用，启用后可一键复制给 AI。</span>
        </div>}
        {loadError && <p className='api-load-error' role='alert'>{loadError}，请确认后端已更新并重启。</p>}
        <div className='api-connection-footer'>
          <code>Authorization: Bearer &lt;MOFLOW_API_KEY&gt;</code>
          <div>
            {origin && <a href={`${origin}/docs`} target='_blank' rel='noreferrer'>交互文档 <ArrowUpRight size={14} /></a>}
            {origin && <a href={`${origin}/openapi.json`} target='_blank' rel='noreferrer'>OpenAPI <ArrowUpRight size={14} /></a>}
          </div>
        </div>
        <p className='api-access-note'>密钥保护 /api/v1。远程接入时仅转发该路径；本机地址只能由同一台电脑上的 AI 工具访问。</p>
      </section>

      <section className='api-access-card'>
        <header className='api-card-header'>
          <div><span className='eyebrow'>ENDPOINTS</span><h3>接口一览</h3></div>
          <span className='api-count'>{ENDPOINTS.length} 个接口 · JSON / HTTP</span>
        </header>
        <div className='api-endpoint-list'>
          {ENDPOINTS.map(([method, path, label]) => <div className='api-endpoint-row' key={`${method} ${path}`}>
            <span className={`api-method ${method.toLowerCase()}`}>{method}</span>
            <code>{path}</code>
            <span>{label}</span>
          </div>)}
        </div>
      </section>

      <section className='api-access-card'>
        <header className='api-card-header'>
          <div><span className='eyebrow'>READY FOR YOUR AI</span><h3>接入说明预览</h3></div>
          <button className='button ghost' onClick={copyBrief} disabled={!normalizedUrl || loadingKey || switching}><Copy size={15} />复制完整说明</button>
        </header>
        <div className='api-brief-wrap'>
          <p>复制后直接粘贴给其他 AI，再告诉它你想发布什么。预览中的密钥使用占位符。</p>
          <textarea aria-label='AI 接入说明预览' readOnly value={brief} spellCheck={false} />
        </div>
      </section>
    </div>
  )
}
