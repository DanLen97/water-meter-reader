// Icon geometry from the user-supplied Water Meter Reader icon set.
// Fixed, local SVG primitives; no HTML parsing, external asset URLs or dynamic markup.
const NS='http://www.w3.org/2000/svg';
const shapes=Object.freeze({
  "calibration":[["path",{"d":"M3 8V3h5m8 0h5v5m0 8v5h-5m-8 0H3v-5M12 8v8m-4-4h8"}]],
  "camera":[["path",{"d":"M3 8a2 2 0 0 1 2-2h3l2-3h4l2 3h3a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"}],["circle",{"cx":"12","cy":"13","r":"3.5"}]],
  "configuration":[["path",{"d":"M5 4v16M12 4v16M19 4v16"}],["path",{"d":"M3 8h4M10 15h4M17 10h4"}]],
  "confirmed":[["circle",{"cx":"12","cy":"12","r":"9"}],["path",{"d":"m8 12 3 3 5-6"}]],
  "delete":[["path",{"d":"M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 10v7m4-7v7"}]],
  "dial":[["circle",{"cx":"12","cy":"12","r":"9"}],["path",{"d":"M12 6v2M6 12h2M16 12h2m-6 0 3.5-3.5"}],["circle",{"cx":"12","cy":"12","r":"1","fill":"currentColor","stroke":"none"}]],
  "history":[["path",{"d":"M4 4v16h16M8 15l4-5 4 3 4-6"}]],
  "home-integration":[["path",{"d":"M3 11 12 3l9 8M6 9v12h12V9M9.5 21v-7h5v7"}]],
  "learning":[["rect",{"x":"4","y":"3","width":"16","height":"18","rx":"2"}],["path",{"d":"M8 8h8M8 12h3M8 16h3m3-2 2 2 3-4"}]],
  "measure":[["path",{"d":"M3 8V4h4m10 0h4v4m0 8v4h-4m-10 0H3v-4"}],["circle",{"cx":"12","cy":"12","r":"4"}]],
  "meter":[["path",{"d":"M4 16a8 8 0 1 1 16 0M12 12l5-5M3 19c3 0 3-2 6-2s3 2 6 2 3-2 6-2"}]],
  "mqtt":[["rect",{"x":"3","y":"9","width":"5","height":"6","rx":"1"}],["rect",{"x":"16","y":"9","width":"5","height":"6","rx":"1"}],["path",{"d":"M8 12h8m-3-3 3 3-3 3"}]],
  "operation":[["path",{"d":"M3 12h4l3-7 4 14 3-7h4"}]],
  "optical-hint":[["path",{"d":"M2.5 12s3.5-6 9.5-6 9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6Z"}],["circle",{"cx":"12","cy":"12","r":"2.5"}]],
  "overview":[["rect",{"x":"3","y":"4","width":"18","height":"16","rx":"2"}],["path",{"d":"M3 10h18M10 10v10"}]],
  "pause":[["path",{"d":"M9 5v14M15 5v14"}]],
  "reference":[["rect",{"x":"3","y":"4","width":"18","height":"16","rx":"2"}],["circle",{"cx":"8","cy":"9","r":"1.5"}],["path",{"d":"m4 17 5-4 3 3 4-5 4 6"}]],
  "refresh":[["path",{"d":"M20 5v5h-5M20 10a8 8 0 0 0-14-4M4 19v-5h5M4 14a8 8 0 0 0 14 4"}]],
  "rename":[["path",{"d":"M13.5 6.5 17.5 10.5M5 19l4.8-1 10-10a2.1 2.1 0 0 0-3-3l-10 10L5 19Z"}]],
  "resume":[["path",{"d":"M8 5l12 7-12 7V5Z"}]],
  "roller-digits":[["rect",{"x":"3","y":"6","width":"18","height":"12","rx":"2"}],["path",{"d":"M9 6v12M15 6v12M5.5 10h1M5.5 14h1M11.5 10h1M11.5 14h1M17.5 10h1M17.5 14h1"}]],
  "schedule":[["circle",{"cx":"12","cy":"12","r":"9"}],["path",{"d":"M12 6v6l4 2"}]],
  "unknown":[["path",{"d":"M9 8a3 3 0 0 1 6 0c0 3-3 3-3 6M12 18h.01"}]],
  "warning":[["path",{"d":"M10.7 4.5a1.5 1.5 0 0 1 2.6 0l8 14a1.5 1.5 0 0 1-1.3 2.2H4a1.5 1.5 0 0 1-1.3-2.2Z"}],["path",{"d":"M12 9v4m0 3.5h.01"}]]
});
export const iconNames=Object.freeze(Object.keys(shapes));
export function uiIcon(kind,{size=16,className=''}={}) {
  const name=Object.hasOwn(shapes,kind)?kind:'unknown';
  const svg=document.createElementNS(NS,'svg');
  const attrs={viewBox:'0 0 24 24',width:size,height:size,fill:'none',stroke:'currentColor','stroke-width':'1.8','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true',focusable:'false','data-icon':name,class:['ui-icon',className].filter(Boolean).join(' ')};
  for(const [key,value] of Object.entries(attrs))svg.setAttribute(key,String(value));
  for(const [tag,props] of shapes[name]){const child=document.createElementNS(NS,tag);for(const [key,value] of Object.entries(props))child.setAttribute(key,value);svg.append(child);}
  return svg;
}
