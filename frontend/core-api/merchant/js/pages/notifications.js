import { merchantRequest as request } from '/static/shared/js/merchant/api.js';
import { API, bootMerchantPage, button, node, showMessage } from '../shell.js';

const notificationLabels = {
  order_placed: 'New order', order_received: 'Warehouse received', order_delivered: 'Delivered',
  order_attempt_failed: 'Delivery attempt failed for', order_returned: 'Returned',
};

async function render(root) {
  let unreadOnly = new URLSearchParams(location.search).get('filter') === 'unread'; let cursor = null;
  const filters = node('div', '', 'merchant-filter-tabs'); const area = node('div'); const more = button('Load more'); more.hidden = true;
  const heading = node('div', '', 'page-intro'); heading.append(node('div')); heading.firstChild.append(node('h2','Notifications'),node('p','Updates for orders handled by your company.'));
  const markAll = button('Mark all as read','button button-secondary'); markAll.addEventListener('click', async () => {
    markAll.disabled = true; try { await request(`${API}/notifications/read`,{method:'POST',body:JSON.stringify({all:true})}); cursor=null; await load(); }
    catch(error){showMessage(area,'Could not update notifications',error.message,{error:true,retry:load});} finally{markAll.disabled=false;}
  }); heading.append(markAll); root.replaceChildren(heading,filters,area,more);
  async function load(append=false) {
    if(!append) cursor=null;
    filters.replaceChildren();
    for(const [value,label] of [['all','All'],['unread','Unread']]){const tab=button(label,`merchant-tab${(unreadOnly?value==='unread':value==='all')?' is-active':''}`);tab.addEventListener('click',()=>{unreadOnly=value==='unread';const url=new URL(location.href);unreadOnly?url.searchParams.set('filter','unread'):url.searchParams.delete('filter');history.replaceState(null,'',url.pathname+url.search);load();});filters.append(tab);}
    if(!append) showMessage(area,'Loading notifications…','Checking recent order activity.'); else more.disabled=true;
    const params=new URLSearchParams({limit:'50',unread_only:String(unreadOnly)});if(append&&cursor)params.set('cursor',cursor);
    try{
      const data=await request(`${API}/notifications?${params}`);if(!append)area.replaceChildren();
      if(!append&&!data.items.length){showMessage(area,unreadOnly?'No unread notifications':'No notifications yet','New order and delivery updates will appear here.');more.hidden=true;return;}
      let list=area.querySelector('ul');if(!list){list=node('ul','','merchant-notification-list');area.append(list);}
      for(const item of data.items){
        const row=node('li','','merchant-notification-row');row.classList.toggle('is-unread',!item.read_at);
        const copy=node('div');copy.append(node('strong',`${notificationLabels[item.type]||item.type.replaceAll('_',' ')} ${item.tracking_token}`),node('span',new Date(item.created_at).toLocaleString()));row.append(copy);
        const open=button('Open order','button button-quiet button-small');
        const navigate=async()=>{open.disabled=true;if(!item.read_at)try{await request(`${API}/notifications/read`,{method:'POST',body:JSON.stringify({ids:[item.id]})});}catch(error){showMessage(area,'Could not mark notification read',error.message,{error:true});open.disabled=false;return;}location.href=`/merchant/orders/${encodeURIComponent(item.order_id)}`;};
        open.addEventListener('click',navigate);row.tabIndex=0;row.setAttribute('role','link');row.addEventListener('click',(event)=>{if(!event.target.closest('button,a'))navigate();});row.addEventListener('keydown',(event)=>{if((event.key==='Enter'||event.key===' ')&&event.target===row){event.preventDefault();navigate();}});row.append(open);list.append(row);
      }
      cursor=data.next_cursor;more.hidden=!cursor;
    }catch(error){showMessage(area,'Notifications could not be loaded',error.message,{error:true,retry:load});}
    finally{more.disabled=false;}
  }
  more.addEventListener('click',()=>load(true));await load();
}

await bootMerchantPage('Notifications','notifications',render);
