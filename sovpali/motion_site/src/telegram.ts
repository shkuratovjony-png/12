// Optional native capabilities must never prevent the web interface from rendering.
export const telegram = () => (window as any).Telegram?.WebApp;
export const webMode = () => Boolean((window as any).__SOVPALI_PAIR__?.web_mode);
export const isMiniApp = () => !webMode() && Boolean(telegram()?.initData);
function safeNative(fn:()=>void) { try{fn()}catch{/* A missing or older native bridge is not a boot failure. */} }
function supports(tg:any,version:string) {
  try{return typeof tg?.isVersionAtLeast==='function'&&tg.isVersionAtLeast(version)}catch{return false}
}
export function timeoutSignal(ms:number) {
  if(typeof AbortSignal!=='undefined'&&typeof AbortSignal.timeout==='function')return AbortSignal.timeout(ms);
  const controller=new AbortController();
  setTimeout(()=>controller.abort(),ms);
  return controller.signal;
}
export function haptic() {
  const tg=telegram();
  if(isMiniApp()&&supports(tg,'6.1'))safeNative(()=>tg.HapticFeedback?.selectionChanged?.());
}
export function setupTelegram() {
  const tg=telegram();
  if(!isMiniApp())return;
  document.documentElement.classList.add('tg-miniapp');
  safeNative(()=>tg.ready?.());
  safeNative(()=>tg.expand?.());
  if(supports(tg,'6.1')){safeNative(()=>tg.setHeaderColor?.('#fff8fb'));safeNative(()=>tg.setBackgroundColor?.('#fff8fb'));}
  if(supports(tg,'7.10'))safeNative(()=>tg.setBottomBarColor?.('#fff8fb'));
  const sync=()=>{
    const style=document.documentElement.style;
    style.setProperty('--mini-top', ((tg.safeAreaInset?.top||0)+(tg.contentSafeAreaInset?.top||0))+'px');
    style.setProperty('--mini-bottom', Math.max(tg.safeAreaInset?.bottom||0,tg.contentSafeAreaInset?.bottom||0)+'px');
  };
  ['safeAreaChanged','contentSafeAreaChanged','viewportChanged'].forEach(event=>safeNative(()=>tg.onEvent?.(event,sync)));
  safeNative(sync);
}
export function fullscreen() {
  const tg=telegram();
  if(isMiniApp()&&supports(tg,'8.0')){haptic();safeNative(()=>tg.isFullscreen?tg.exitFullscreen?.():tg.requestFullscreen?.());}
}
