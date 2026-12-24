// 只在 TaskHub 发起的设备分享页自动连接，保留 MeshCentral 原有通知。
if (location.pathname.endsWith('/sharing')
  && new URLSearchParams(location.search).get('taskhub_autoconnect') === '1') {
  document.addEventListener('DOMContentLoaded', () => {
    const button = document.getElementById('connectbutton1')
    if (!button) return
    const canvas = document.getElementById('Desk')
    const area = document.getElementById('deskarea3x')
    const snapshot = new URLSearchParams(location.search).get('taskhub_snapshot') === '1'
    let parentOrigin
    // 内网窗口定期汇报 MeshCentral 的已连接状态，父页可在中途断线时切换入口。
    if (!snapshot && location.origin === 'https://10.1.0.43:19443') {
      setInterval(() => {
        if (parentOrigin === 'https://taskhub.waai.space' && window.desktop?.State === 3) reportSize()
      }, 1500)
    }
    // MeshCentral 1.3.2 用 1024 表示原始尺寸，帧间隔单位为毫秒。
    // 调整远端编码，避免只缩小本地画布却仍传输完整桌面。
    const profiles = { fast: [30, 512, 67], normal: [55, 768, 50], fine: [80, 1024, 40] }
    let qualityTimer
    function changeQuality(mode) {
      if (!Object.hasOwn(profiles, mode)) return
      clearTimeout(qualityTimer)
      const [quality, scaling, framerate] = profiles[mode]
      if (window.desktopsettings) Object.assign(window.desktopsettings, { quality, scaling, framerate })
      function apply(remaining) {
        const desktop = window.desktop
        if (desktop?.State === 3 && desktop.m?.SendCompressionLevel) {
          desktop.m.SendCompressionLevel(1, quality, scaling, framerate)
        } else if (remaining > 0) {
          qualityTimer = setTimeout(() => apply(remaining - 1), 250)
        }
      }
      apply(40)
    }
    function reportSize() {
      if (!parentOrigin || !canvas || !area) return
      window.parent.postMessage({
        type: 'taskhub:desktop-size',
        connected: window.desktop?.State === 3,
        width: canvas.width,
        height: canvas.height,
        chromeHeight: window.innerHeight - area.clientHeight,
      }, parentOrigin)
    }
    window.addEventListener('message', (event) => {
      if (event.source !== window.parent) return
      if (!snapshot && event.data?.type === 'taskhub:quality') {
        changeQuality(event.data.mode)
        return
      }
      if (snapshot && event.data === 'taskhub:snapshot-request') {
        // 等待远程帧绘制，再向请求方发送一张缩小的 JPEG。
        const timer = setInterval(() => {
          if (!canvas || !window.desktop || window.desktop.State !== 3) return
          clearInterval(timer)
          setTimeout(() => {
            const thumb = document.createElement('canvas')
            thumb.width = Math.min(canvas.width, 480)
            thumb.height = Math.round(canvas.height * thumb.width / canvas.width)
            thumb.getContext('2d').drawImage(canvas, 0, 0, thumb.width, thumb.height)
            window.parent.postMessage({ type: 'taskhub:snapshot', image: thumb.toDataURL('image/jpeg', 0.7) }, event.origin)
          }, 700)
        }, 250)
        setTimeout(() => clearInterval(timer), 8000)
        return
      }
      if (event.data !== 'taskhub:desktop-size-request') return
      parentOrigin = event.origin
      reportSize()
    })
    if (canvas) {
      new MutationObserver(reportSize).observe(canvas, {
        attributes: true,
        attributeFilter: ['width', 'height'],
      })
    }
    const observer = new MutationObserver(connect)
    function connect() {
      if (button.disabled || !button.getClientRects().length) return
      observer.disconnect()
      button.click()
    }
    observer.observe(button, { attributes: true })
    observer.observe(button.parentElement, { attributes: true })
    connect()
    setTimeout(() => observer.disconnect(), 30000)
  })
}
