(()=>{'use strict';
function el(tag,className,text){const node=document.createElement(tag);if(className)node.className=className;if(text!==undefined)node.textContent=text;return node}
function render(o){
 const host=o.host;if(!host)return;host.replaceChildren();
 if(!o.selected){host.appendChild(el('div','empty','هذه المنصة غير محددة ضمن أهداف المسودة.'));return}
 const device=el('div','preview-device preview-'+(o.mode||'mobile'));
 const brand=el('div','preview-brand');brand.appendChild(el('span','preview-avatar',o.platform==='youtube'?'▶':o.platform==='facebook'?'f':'◎'));brand.appendChild(el('span','',o.accountName||o.label));device.appendChild(brand);
 if(o.platform==='youtube'){
  if(o.title)device.appendChild(el('div','preview-title',o.title));
  device.appendChild(el('div','preview-meta',String((o.title||'').length)+' / 100 حرف · '+(o.short?'YouTube Short':'فيديو')));
  device.appendChild(el('div','preview-copy',o.copy||'ستظهر معاينة الوصف هنا بعد إدخاله.'));
  device.appendChild(el('div','preview-meta',String(o.descriptionLength||0)+' / 5,000 حرف للوصف'));
  if(o.short)device.appendChild(el('span','preview-badge','YouTube Short'));
  device.appendChild(el('span','preview-badge','الخصوصية: '+({private:'خاص',unlisted:'غير مدرج',public:'عام'}[o.privacy]||'خاص')));
 }else if(o.platform==='facebook'){
  device.appendChild(el('div','preview-copy',o.copy||'ستظهر معاينة نص المنشور هنا بعد إدخاله.'));
  if(o.linkUrl){const card=el('div','preview-link-card');card.appendChild(el('strong','',o.linkHost||'رابط خارجي'));card.appendChild(el('span','',o.linkUrl));device.appendChild(card)}
  device.appendChild(el('div','preview-meta','Facebook Page · معاينة '+(o.mode==='desktop'?'سطح المكتب':'الهاتف')));
 }else{
  device.appendChild(el('div','preview-badge',String(o.postType||'feed').toUpperCase()));
  device.appendChild(el('div','preview-copy',o.copy||'ستظهر معاينة الكابتشن هنا بعد إدخاله.'));
  device.appendChild(el('div','preview-meta',String(o.captionLength||0)+' / 2,200 حرف · '+String(o.hashtagCount||0)+' / 30 هاشتاغ'));
  if(o.tags)device.appendChild(el('div','preview-copy',o.tags));
 }
 if(o.mediaType&&o.mediaType!=='none'){const media=el('div','preview-media-placeholder','بيانات وسيط مُدخلة · لم يتم رفع أو تحميل ملف للمعاينة.');media.style.aspectRatio=o.platform==='instagram'?(o.postType==='reel'?'9 / 16':o.postType==='carousel'?'1 / 1':'4 / 5'):o.platform==='facebook'?'1.91 / 1':'16 / 9';device.appendChild(media)}
 device.appendChild(el('div','preview-meta','معاينة تقريبية داخل HT STUDIO · ليست لقطة مطابقة لتطبيق المنصة'));host.appendChild(device)
}
window.HTStudioPreviews={render};
})();
