/* Shared HT STUDIO RTL notifications and fail-closed confirmation dialogs. */
(function(root){"use strict";
 const noop=Object.freeze({update:function(){},close:function(){}});
 function notify(message,options){
  const o=options||{},type=["success","error","warning","loading"].includes(o.type)?o.type:"info";
  const duration=Number.isFinite(Number(o.duration))?Math.max(0,Number(o.duration)):4200;
  try{const doc=root.document;if(!doc||!doc.body)return noop;let stack=doc.getElementById("htNotifyStack");
   if(!stack){stack=doc.createElement("div");stack.id="htNotifyStack";stack.className="ht-notify-stack";stack.setAttribute("aria-live","polite");stack.setAttribute("aria-relevant","additions text");doc.body.appendChild(stack)}
   const toast=doc.createElement("div");toast.className="ht-notify-toast ht-notify-"+type;toast.setAttribute("role",type==="error"?"alert":"status");
   const label=doc.createElement("span");label.className="ht-notify-message";label.textContent=String(message==null?"":message);toast.appendChild(label);stack.appendChild(toast);let timer=null;
   function close(){if(timer)root.clearTimeout(timer);timer=null;if(toast.parentNode)toast.parentNode.removeChild(toast);if(!stack.children.length&&stack.parentNode)stack.parentNode.removeChild(stack)}
   function update(nextMessage,nextType,nextDuration){if(!toast.parentNode)return noop;if(timer)root.clearTimeout(timer);timer=null;label.textContent=String(nextMessage==null?"":nextMessage);
    const safeType=["success","error","warning","loading"].includes(nextType)?nextType:"info";toast.className="ht-notify-toast ht-notify-"+safeType;toast.setAttribute("role",safeType==="error"?"alert":"status");
    const ms=Number.isFinite(Number(nextDuration))?Math.max(0,Number(nextDuration)):4200;if(ms>0)timer=root.setTimeout(close,ms);return {update,close}}
   if(duration>0)timer=root.setTimeout(close,duration);return {update,close}
  }catch(error){try{root.console&&root.console.error("HT STUDIO notification failed",error)}catch(_){}return noop}
 }
 notify.loading=msg=>notify(msg||"جارٍ التنفيذ…",{type:"loading",duration:0});notify.success=msg=>notify(msg,{type:"success",duration:4500});notify.error=msg=>notify(msg,{type:"error",duration:7000});root.htNotify=notify;
 function htConfirm(message,options){return new Promise(resolve=>{
  let overlay=null,settled=false,keyHandler=null;const doc=root.document,previousFocus=doc&&doc.activeElement;
  function finish(accepted){if(settled)return;settled=true;try{if(doc&&keyHandler)doc.removeEventListener("keydown",keyHandler);if(overlay&&overlay.parentNode)overlay.parentNode.removeChild(overlay);if(previousFocus&&typeof previousFocus.focus==="function")previousFocus.focus()}catch(_){accepted=false}resolve(accepted===true)}
  try{if(!doc||!doc.body)return finish(false);const o=options||{};overlay=doc.createElement("div");overlay.className="ht-confirm-overlay";overlay.setAttribute("dir","rtl");
   const panel=doc.createElement("section");panel.className="ht-confirm-panel";panel.setAttribute("role",o.danger?"alertdialog":"dialog");panel.setAttribute("aria-modal","true");panel.setAttribute("aria-labelledby","htConfirmTitle");panel.setAttribute("aria-describedby","htConfirmMessage");
   const title=doc.createElement("h2");title.className="ht-confirm-title";title.id="htConfirmTitle";title.textContent=String(o.title||"تأكيد الإجراء");
   const body=doc.createElement("p");body.className="ht-confirm-message";body.id="htConfirmMessage";body.textContent=String(message==null?"":message);
   const actions=doc.createElement("div");actions.className="ht-confirm-actions";
   const cancel=doc.createElement("button");cancel.type="button";cancel.className="ht-confirm-button ht-confirm-cancel";cancel.textContent=String(o.cancelText||"إلغاء");cancel.addEventListener("click",()=>finish(false));
   const accept=doc.createElement("button");accept.type="button";accept.className="ht-confirm-button ht-confirm-accept"+(o.danger?" is-danger":"");accept.textContent=String(o.confirmText||"تأكيد");accept.addEventListener("click",()=>finish(true));
   actions.append(cancel,accept);panel.append(title,body,actions);overlay.appendChild(panel);overlay.addEventListener("click",event=>{if(event.target===overlay)finish(false)});
   keyHandler=event=>{if(event.key==="Escape"){event.preventDefault();finish(false);return}if(event.key==="Tab"){const active=doc.activeElement;if(event.shiftKey&&active===cancel){event.preventDefault();accept.focus()}else if(!event.shiftKey&&active===accept){event.preventDefault();cancel.focus()}}};
   doc.addEventListener("keydown",keyHandler);doc.body.appendChild(overlay);accept.focus()
  }catch(error){try{root.console&&root.console.error("HT STUDIO confirmation failed closed",error)}catch(_){}finish(false)}
 })}
 root.htConfirm=htConfirm;
 root.htLocalizeStudioMessage=function(message){let value=String(message==null?"":message);
  value=value.replace(/Media size has not been declared\s*;\s*the source file has not been inspected\.?/gi,"لم يتم تحديد حجم الوسيط؛ ولم يُفحص الملف المصدر بعد.");
  value=value.replace(/Media size has not been declared\.?/gi,"لم يتم تحديد حجم الوسيط.");
  value=value.replace(/The source file has not been inspected\.?/gi,"لم يُفحص الملف المصدر بعد.");
  value=value.replace(/Source file has not been inspected\.?/gi,"لم يُفحص الملف المصدر بعد.");return value
 };
})(typeof window!=="undefined"?window:globalThis);
