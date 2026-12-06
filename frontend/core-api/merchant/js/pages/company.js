import { merchantRequest as request } from '/static/shared/js/merchant/api.js';
import { API, bootMerchantPage, button, node, showMessage, showToast } from '../shell.js';

async function render(root,me){
  const area=node('div');root.replaceChildren(area);
  async function load(){
    showMessage(area,'Loading company…','Retrieving merchant contact details.');
    try{
      const company=await request(`${API}/company`);area.replaceChildren();
      const intro=node('div','','page-intro');intro.append(node('div'));intro.firstChild.append(node('h2','Company'),node('p','Company name and active status are managed by platform administrators.'));area.append(intro);
      const panel=node('section','','panel merchant-content-panel');panel.append(node('h3',company.name),node('p',company.is_active?'Active company':'Inactive company'));
      const form=node('form','','merchant-company-form');const email=node('input');email.type='email';email.value=company.contact.email||'';email.autocomplete='email';const phone=node('input');phone.type='tel';phone.value=company.contact.phone||'';phone.placeholder='+919876543210';phone.autocomplete='tel';
      const emailLabel=node('label','Contact email');emailLabel.append(email);const phoneLabel=node('label','Contact phone');phoneLabel.append(phone);form.append(emailLabel,phoneLabel);
      if(me.member_role==='owner'){
        const message=node('p','','merchant-inline-message');const save=button('Save contact details','button button-primary');save.type='submit';form.append(save,message);
        form.addEventListener('submit',async(event)=>{event.preventDefault();save.disabled=true;message.textContent='Saving…';message.classList.remove('is-error');try{await request(`${API}/company`,{method:'PATCH',body:JSON.stringify({contact_email:email.value.trim()||null,contact_phone:phone.value.trim()||null})});showToast('Company contact details saved.');await load();}catch(error){message.textContent=error.message;message.classList.add('is-error');}finally{save.disabled=false;}});
      }else{email.disabled=true;phone.disabled=true;form.append(node('p','Only a merchant owner can edit contact details.'));}
      panel.append(form);area.append(panel);
    }catch(error){showMessage(area,'Company details could not be loaded',error.message,{error:true,retry:load});}
  }
  window.addEventListener('merchant:refresh',load);await load();
}

await bootMerchantPage('Company','company',render);
