import { merchantRequest as request } from '/static/shared/js/merchant/api.js';
import { API, bootMerchantPage, button, node, showMessage, showToast } from '../shell.js';

async function render(root, me) {
  let team=[];const area=node('div');const feedback=node('p','','merchant-inline-message');root.replaceChildren(area);
  async function load(){
    showMessage(area,'Loading team…','Retrieving company members.');
    try{
      team=await request(`${API}/team`);area.replaceChildren();
      const intro=node('div','','page-intro');intro.append(node('div'));intro.firstChild.append(node('h2','Team'),node('p','Company users share the merchant portal.'));feedback.textContent='';feedback.classList.remove('is-error');area.append(intro,feedback);
      if(me.member_role==='owner'){
        const addPanel=node('section','','panel merchant-content-panel');addPanel.append(node('h3','Add team member'));
        const form=node('form','','merchant-team-form');
        const fullName=node('input');fullName.required=true;fullName.maxLength=200;fullName.autocomplete='name';
        const email=node('input');email.type='email';email.autocomplete='email';
        const phone=node('input');phone.type='tel';phone.placeholder='+919876543210';phone.autocomplete='tel';
        const nameLabel=node('label','Full name');nameLabel.append(fullName);const emailLabel=node('label','Email (or provide phone)');emailLabel.append(email);const phoneLabel=node('label','Phone (or provide email)');phoneLabel.append(phone);
        const message=node('p','','merchant-inline-message');const submit=button('Add member','button button-primary');submit.type='submit';
        form.append(nameLabel,emailLabel,phoneLabel,submit,message);addPanel.append(form);area.append(addPanel);
        form.addEventListener('submit',async(event)=>{event.preventDefault();const hasEmail=Boolean(email.value.trim());const hasPhone=Boolean(phone.value.trim());if(hasEmail===hasPhone){message.textContent='Provide exactly one email or phone number.';return;}submit.disabled=true;message.textContent='Creating account…';
          try{const result=await request(`${API}/team`,{method:'POST',body:JSON.stringify({full_name:fullName.value.trim(),email:hasEmail?email.value.trim():null,phone:hasPhone?phone.value.trim():null})});form.reset();showSetupLink(result.setup_link);await load();}
          catch(error){message.textContent=error.message;message.classList.add('is-error');}finally{submit.disabled=false;}
        });
      }
      const panel=node('section','','panel merchant-content-panel');panel.append(node('h3','Members'));
      if(!team.length)panel.append(node('p','No team members yet.'));
      else{
        const wrap=node('div','','table-wrap');const table=node('table');const head=node('thead');const hr=node('tr');for(const t of ['Identifier','Level','Status','Last login','Actions'])hr.append(node('th',t));head.append(hr);const body=node('tbody');
        for(const member of team){const row=node('tr');row.append(node('td',member.email||member.phone),node('td',member.member_role),node('td',member.is_active?'Active':'Inactive'),node('td',member.last_login_at?new Date(member.last_login_at).toLocaleString():'Never'));
          const actions=node('td','','merchant-row-actions');if(me.member_role==='owner'&&member.is_active){
            const select=node('select');for(const level of ['member','owner']){const option=node('option',level);option.value=level;option.selected=member.member_role===level;select.append(option);}const save=button('Update level','button button-secondary button-small');save.addEventListener('click',async()=>{save.disabled=true;try{await request(`${API}/team/${encodeURIComponent(member.user_id)}`,{method:'PATCH',body:JSON.stringify({member_role:select.value})});await load();}catch(error){feedback.textContent=error.message;feedback.classList.add('is-error');}finally{save.disabled=false;}});actions.append(select,save);
            if(member.user_id!==me.user.id){const disable=button('Deactivate','button button-quiet button-small');disable.addEventListener('click',async()=>{if(!window.confirm(`Deactivate ${member.email||member.phone}?`))return;disable.disabled=true;try{await request(`${API}/team/${encodeURIComponent(member.user_id)}`,{method:'DELETE',body:'{}'});await load();}catch(error){feedback.textContent=error.message;feedback.classList.add('is-error');disable.disabled=false;}});actions.append(disable);}
            const regenerate=button('Regenerate setup link','button button-quiet button-small');regenerate.addEventListener('click',async()=>{regenerate.disabled=true;try{const result=await request(`${API}/team/${encodeURIComponent(member.user_id)}/setup-link`,{method:'POST',body:'{}'});showSetupLink(result.setup_link);}catch(error){showToast(error.message,'error');}finally{regenerate.disabled=false;}});actions.append(regenerate);
          }row.append(actions);body.append(row);}
        table.append(head,body);wrap.append(table);panel.append(wrap);
      }area.append(panel);
    }catch(error){showMessage(area,'Team could not be loaded',error.message,{error:true,retry:load});}
  }
  function showSetupLink(link){
    const dialog=document.createElement('dialog');const form=document.createElement('form');form.method='dialog';
    form.append(node('h2','Password setup link'),node('p','Copy this one-time link now. It expires in 72 hours and cannot be shown again.'));
    const input=node('input');input.readOnly=true;input.value=link.url;const field=node('label','Setup link');field.append(input);form.append(field,node('p',`Expires ${new Date(link.expires_at).toLocaleString()}`));
    const actions=node('div','','dialog-actions');const copy=button('Copy link','button button-primary');copy.addEventListener('click',async()=>{try{await navigator.clipboard.writeText(link.url);showToast('Setup link copied.');}catch{input.select();showToast('Copy is unavailable; select and copy the link.','error');}});const close=button('Close','button button-secondary');close.type='submit';actions.append(copy,close);form.append(actions);dialog.append(form);document.body.append(dialog);dialog.addEventListener('close',()=>dialog.remove());dialog.showModal();input.select();
  }
  window.addEventListener('merchant:refresh',load);await load();
}

await bootMerchantPage('Team','team',render);
