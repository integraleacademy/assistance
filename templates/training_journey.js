    // Enhance the existing public CRM form. The telephone desk keeps its appointment flow.
    publicJourney = (() => {
      const contact = ['nom', 'prenom', 'mail', 'mail_confirm', 'telephone'];
      const review = document.getElementById('journeyReview');
      const finalField = 'accord_transmission';
      const profile = ['cnaps_ok', 'garde_vue', 'titre_sejour'];
      const firstAid = 'ssiap_secourisme_valide';
      const titles = {
        nom:'Nom', prenom:'Prénom', mail:'Adresse e-mail', mail_confirm:'Confirmation de l’e-mail',
        telephone:'Téléphone', formation:'Formation', centre:'Centre', dates:'Session ou examen',
        cpf_consulte:'Consultation du CPF', cpf_montant:'Montant disponible sur le CPF',
        france_travail:'Demande de financement à France Travail', ft_refus_ok:'Financement en cas de refus',
        financement_perso:'Financement personnel ou CPF suffisant', identite_numerique:'Identité Numérique La Poste',
        cnaps_ok:'Carte professionnelle CNAPS', garde_vue:'Garde à vue ou empreintes',
        titre_sejour:'Titre de séjour', ssiap_secourisme_valide:'Certificat de secourisme',
        souhaite_devis:'Demande de devis détaillé'
      };
      const control = key => form.elements.namedItem(key);
      const remote = () => formation.value === 'DESP_VAE';
      const reviewing = () => currentStep === 4 && question === finalField;
      const title = i => slides[i].querySelector('.step-title');
      let question = 'cpf_consulte', editing = false, firstInput = false, confirmed = false;
      let field = '', last = '', seq = 0;
      const hint = document.createElement('span');
      hint.className = 'journey-hint';
      const warning = document.createElement('p');
      warning.id = 'journeyAlert';
      warning.className = 'validation';
      warning.setAttribute('role','alert');
      const notice = document.getElementById('presetCourse');
      const wrapper = form.closest('.form-wrapper');
      form.classList.add('guided');
      form.noValidate = true;
      cpfMontant.previousElementSibling.htmlFor = cpfMontant.id;
      // The public route can change while navigating backwards. Derive it from current answers.
      function questions() {
        const code = formation.value;
        return ['cpf_consulte', ...(cpfConsulte.value === 'OUI' ? ['cpf_montant'] : []),
          'france_travail', franceTravail.value === 'OUI' ? 'ft_refus_ok' : 'financement_perso',
          'identite_numerique', ...(['APS','A3P'].includes(code) ? profile : []),
          ...(['SSIAP','SSIAP3'].includes(code) ? [firstAid] : []), 'souhaite_devis', finalField];
      }
      function path() {
        return ['nom', 'formation', ...(remote() ? [] : ['centre','dates']), ...questions()];
      }
      function current() {
        return ['nom', 'formation', 'centre', 'dates', question][currentStep];
      }
      // No input values, draft id, advertising identifier or contact information in these events.
      function progress(key, state = 'view') {
        field = key;
        if (!journeyTicket || confirmed || navigator.doNotTrack === '1' || navigator.globalPrivacyControl === true) return;
        const course = formation.value;
        const marker = [key, course, state].join('/');
        if (last === marker) return;
        last = marker;
        const body = JSON.stringify({ticket:journeyTicket, seq:++seq, course, field:key, state});
        try {
          if (state === 'leave' && navigator.sendBeacon?.('/api/parcours-formation',new Blob([body], {type:'application/json'}))) return;
          if (window.fetch) fetch('/api/parcours-formation',{method:'POST', credentials:'omit', referrerPolicy:'no-referrer',
            headers:{'Content-Type':'application/json'}, body, keepalive:true}).catch(() => {});
        } catch { /* Optional reporting must not prevent navigation. */ }
      }
      function clearError() {
        warning.remove();
        form.querySelectorAll('[aria-invalid=true]').forEach(node => {
          node.removeAttribute('aria-invalid');
          if (node.getAttribute('aria-describedby') === warning.id) node.removeAttribute('aria-describedby');
        });
      }
      function error(key) {
        const node = control(key);
        if (key === 'centre') return !isStep3Complete() && 'Choisissez votre centre de formation.';
        if (key === 'dates' && !datesSelect.required) return '';
        if (!node.value.trim()) return 'Merci de compléter ce champ.';
        if (key === 'mail' && !node.validity.valid) return 'Vérifiez votre adresse e-mail.';
        if (key === 'mail_confirm' && mail.value.trim().toLowerCase() !== mail2.value.trim().toLowerCase())
          return 'Les deux adresses e-mail sont différentes.';
        if (key === 'telephone' && !/^\+?\d{8,15}$/.test(node.value.replace(/[\s.()\-]/g,'')))
          return 'Vérifiez le numéro de téléphone et son indicatif.';
        if (key === 'cpf_montant' && !node.validity.valid) return 'Indiquez le montant en euros entiers.';
        return '';
      }
      function invalid(keys) {
        return keys.flatMap(k => k === 'nom' ? contact : [k]).find(k => k !== finalField && error(k));
      }
      function explain(key) {
        const node = control(key);
        warning.textContent = error(key);
        if (contact.includes(key) || key === 'formation' || key === 'cpf_montant') {
          node.insertAdjacentElement('afterend',warning);
          node.setAttribute('aria-invalid','true');
          node.setAttribute('aria-describedby',warning.id);
          node.focus();
        } else {
          stepElements[currentStep].appendChild(warning);
        }
      }
      function valueFor(key) {
        if (key === 'centre') return selectedCentre() === 'paris' ? 'Paris' : 'Puget-sur-Argens · Côte d’Azur';
        if (key === 'formation') return formation.selectedOptions[0].textContent;
        if (key === 'dates') return datesSelect.value ? datesSelect.selectedOptions[0].textContent : 'Recevoir les prochaines dates';
        const value = control(key).value;
        if (key === 'cpf_montant') return value + ' €';
        return contact.includes(key) ? value : value === 'OUI' ? 'Oui' : 'Non';
      }
      function summary() {
        const list = document.getElementById('reviewAnswers');
        list.replaceChildren();
        for (const key of path().slice(0,-1)) {
          const row = document.createElement('button'), values = document.createElement('span');
          row.type='button';
          row.className='review-row';
          for (const name of key === 'nom' ? contact : [key]) {
            const item = document.createElement('span'), answer = document.createElement('strong');
            answer.textContent = valueFor(name);
            item.textContent = titles[name];
            item.append(answer);
            values.append(item);
          }
          const edit = document.createElement('span');
          edit.textContent = 'Modifier';
          row.append(values,edit);
          row.addEventListener('click', () => { editing = true; move(key); });
          list.append(row);
        }
      }
      function resetChoice() {
        requestConsent.checked = false;
        prepareGoogleClickForSubmission();
        updateSubmitButtons();
      }
      function move(key) {
        if (reviewing()) resetChoice();
        clearError();
        const index = ['nom','formation','centre','dates'].indexOf(key);
        if (index < 0) question=key;
        if (key === finalField) {
          editing=false;
          summary();
        }
        goToSlide(index < 0 ? 4 : index);
      }
      function back() {
        editing = false;
        const steps=path();
        move(steps[Math.max(0,steps.indexOf(current()) - 1)]);
      }
      function next() {
        if (reviewing()) return;
        clearError();
        const bad = invalid([current()]);
        if (bad) return explain(bad);
        const steps = path();
        const after = steps[steps.indexOf(current()) + 1];
        const target = editing || after === finalField ? (invalid(steps) || finalField) : after;
        move(contact.includes(target) ? 'nom' : target);
      }
      function questionView() {
        const selected = control(question);
        const card = selected.closest('.step5-card');
        step5Cards.forEach(item => item.classList.toggle('hidden', item !== card));
        // Some dependent questions share a card in the appointment form.
        for (const [index, root] of [[0,'cpf_consulte'], [1,'france_travail']]) {
          step5Cards[index].querySelectorAll(':scope > label, :scope > .yn-choice').forEach(el => {
            el.hidden = question !== root;
          });
        }
        blocCpfMontant.classList.toggle('hidden', question !== 'cpf_montant');
        cpfLinkNote.classList.toggle('hidden', question !== 'cpf_consulte');
        identiteLinkNote.classList.toggle('hidden', question !== 'identite_numerique');
        blocFranceTravail.classList.toggle('hidden', question !== 'ft_refus_ok');
        blocPerso.classList.toggle('hidden', question !== 'financement_perso');
        cnapsQuestions.forEach(el => el.classList.toggle('hidden', !el.contains(selected)));
        for (const btn of form.querySelectorAll('.yn-btn')) {
          const selectedValue = document.getElementById(btn.closest('.yn-choice').dataset.for).value;
          btn.classList.toggle('active',btn.dataset.value===selectedValue);
          btn.setAttribute('aria-pressed',String(btn.dataset.value===selectedValue));
        }
      }
      function render() {
        const visible = remote() ? [0,1,4] : [0,1,2,3,4];
        const steps = questions();
        const index = steps.indexOf(question);
        const position = visible.indexOf(currentStep);
        progressPills.forEach((pill,i) => {
          pill.hidden = !visible.includes(i);
          pill.querySelector('.progress-index').textContent = i < currentStep ? '✓' : (visible.indexOf(i)+1)+'.';
          if (i===currentStep) pill.setAttribute('aria-current','step');
          else pill.removeAttribute('aria-current');
          slides[i].classList.toggle('current', i===currentStep);
          slides[i].inert = i !== currentStep;
        });
        const fraction = currentStep===4 ? (index+1)/steps.length : 1;
        progressBar.style.width = (100 * (position+fraction)/visible.length) + '%';
        notice.hidden = !formation.value || !!document.querySelector('#websiteChoiceSummary:not([hidden])');
        if (!notice.hidden) notice.textContent = formation.selectedOptions[0].textContent + ' · Choix modifiable à l’étape suivante.';
        review.hidden = !reviewing();
        hint.remove();
        if (currentStep===4) {
          const heading = title(4);
          heading.querySelector('.step-num').textContent = visible.length;
          heading.lastChild.textContent = ' ' + (reviewing() ? 'Votre demande' :
            question === 'souhaite_devis' ? 'Votre devis' :
            [...profile, firstAid].includes(question) ? 'Votre profil' : 'Financement de votre formation');
          questionView();
        }
        const automatic = currentStep===2 || (currentStep===3 && datesSelect.required)
          || (currentStep===4 && question!=='cpf_montant' && !reviewing());
        const button = nextBtns[currentStep];
        button.classList.toggle('hidden', automatic || reviewing());
        button.textContent = editing ? 'Enregistrer la modification' : 'Continuer ma demande';
        if (automatic) {
          hint.textContent = currentStep===4 ? 'Question '+ (index+1) +' sur '+ (steps.length-1)
            : currentStep===2 ? 'Choisissez votre centre' : 'Choisissez une date';
          button.parentElement.append(hint);
        }
        if (currentStep>0) progress(current());
      }
      function focus() {
        const heading = title(currentStep);
        heading.tabIndex = -1;
        heading.focus({preventScroll:true});
        if (window.matchMedia('(max-width:820px)').matches) wrapper.scrollIntoView({block:'start',behavior:'instant'});
        else window.scrollTo({top:0,behavior:'instant'});
        if (currentStep===0 && firstInput) progress('nom');
      }
      function changedCourse() {
        question='cpf_consulte';
        for (const name of [...profile, firstAid]) control(name).value='';
        if (websiteChoice && formation.value !== websiteChoice.formation) {
          websiteChoice = null;
          const previous = document.getElementById('websiteChoiceSummary');
          if (previous) previous.hidden=true;
        }
        clearError();
      }
      function canSend() {
        if (!reviewing()) return false;
        const missing = invalid(path());
        if (!missing) return true;
        move(contact.includes(missing) ? 'nom' : missing);
        explain(missing);
        return false;
      }
      form.addEventListener('input',event => {
        if (contact.includes(event.target.name)) {
          firstInput=true;
          progress(event.target.name);
        }
        if (event.target.getAttribute('aria-invalid')) clearError();
      });
      form.addEventListener('focusin',event => {
        if (firstInput && contact.includes(event.target.name)) progress(event.target.name);
      });
      form.addEventListener('keydown',event => {
        if (event.key!=='Enter' || event.isComposing || event.target.tagName !== 'INPUT' || reviewing()) return;
        event.preventDefault();
        const index = contact.indexOf(event.target.name);
        if (index>=0 && index<contact.length-1 && !error(event.target.name)) control(contact[index+1]).focus();
        else next();
      });
      window.addEventListener('pagehide',() => { if (!confirmed) progress(field,'leave'); });
      window.addEventListener('pageshow', event => {
        if (event.persisted && !confirmed) {
          abandonedDraftSent=false;
          progress(field);
        }
      });
      progress('');
      return { next, back, focus, render, changedCourse, reviewing, canSend,
        started:() => firstInput, received:() => { confirmed=true; },
        recheckDates:() => { resetChoice(); editing=true; },
        answered:target => {
          if (currentStep===4 && target.name===question) next();
        }
      };
    })();
