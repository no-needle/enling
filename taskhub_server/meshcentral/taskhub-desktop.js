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
    function reportSize() {
      if (!parentOrigin || !canvas || !area) return
      window.parent.postMessage({
        type: 'taskhub:desktop-size',
        width: canvas.width,
        height: canvas.height,
        chromeHeight: window.innerHeight - area.clientHeight,
      }, parentOrigin)
    }
    window.addEventListener('message', (event) => {
      if (event.source !== window.parent) return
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
