(() => {
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';

  // Floating shop assistant shared by storefront, checkout and order pages.
  const chatToggle = document.getElementById('chatToggle');
  const chatClose = document.getElementById('chatClose');
  const chatPanel = document.getElementById('chatPanel');
  const chatForm = document.getElementById('chatForm');
  const chatInput = document.getElementById('chatInput');
  const chatMessages = document.getElementById('chatMessages');

  function setChatOpen(open) {
    if (!chatPanel || !chatToggle) return;
    chatPanel.hidden = !open;
    chatToggle.setAttribute('aria-expanded', String(open));
    if (open) chatInput?.focus();
  }
  chatToggle?.addEventListener('click', () => setChatOpen(chatPanel.hidden));
  chatClose?.addEventListener('click', () => setChatOpen(false));

  function appendBubble(text, who) {
    if (!chatMessages) return;
    const bubble = document.createElement('div');
    bubble.className = `chat-bubble ${who}`;
    bubble.textContent = text;
    chatMessages.appendChild(bubble);
    chatMessages.scrollTop = chatMessages.scrollHeight;
    return bubble;
  }

  chatForm?.addEventListener('submit', async (event) => {
    event.preventDefault();
    const message = chatInput.value.trim();
    if (!message) return;
    appendBubble(message, 'user');
    chatInput.value = '';
    const pending = appendBubble('One sec…', 'assistant');
    const submit = chatForm.querySelector('button');
    if (submit) submit.disabled = true;
    try {
      const response = await fetch('/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
        body: JSON.stringify({ message })
      });
      const data = await response.json();
      pending.textContent = data.reply || 'Let me check that for you.';
    } catch (_) {
      pending.textContent = 'I could not reach the shop right now. Please try again.';
    } finally {
      if (submit) submit.disabled = false;
      chatInput.focus();
    }
  });

  // Checkout summary and delivery selection.
  const checkoutForm = document.getElementById('checkoutForm');
  if (checkoutForm) {
    const productId = Number(checkoutForm.dataset.productId);
    const itemPrice = Number(document.getElementById('itemPrice')?.dataset.price || 0);
    const shippingRadios = [...checkoutForm.querySelectorAll('input[name="delivery_method"]')];
    const shippingPrice = document.getElementById('shippingPrice');
    const quantity = document.getElementById('quantity');
    const summaryQuantity = document.getElementById('summaryQuantity');
    const orderTotal = document.getElementById('orderTotal');
    const pepWrap = document.getElementById('pepStoreWrap');
    const pepInput = document.getElementById('pepStore');
    const error = document.getElementById('checkoutError');
    const submit = document.getElementById('checkoutSubmit');

    function selectedDelivery() {
      return shippingRadios.find((radio) => radio.checked)?.value || 'PAXI Pep';
    }
    function updateSummary() {
      const delivery = selectedDelivery();
      const ship = delivery === 'PAXI Pep' ? 60 : 80;
      const qty = Number(quantity.value || 1);
      shippingPrice.textContent = `R${ship}`;
      summaryQuantity.textContent = String(qty);
      orderTotal.textContent = `R${itemPrice * qty + ship}`;
      pepWrap.hidden = delivery !== 'PAXI Pep';
      pepInput.required = delivery === 'PAXI Pep';
    }
    shippingRadios.forEach((radio) => radio.addEventListener('change', updateSummary));
    quantity.addEventListener('change', updateSummary);
    updateSummary();

    checkoutForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      error.textContent = '';
      submit.disabled = true;
      submit.textContent = 'CREATING ORDER…';
      const form = new FormData(checkoutForm);
      const payload = {
        product_id: productId,
        customer_name: form.get('customer_name'),
        customer_phone: form.get('customer_phone'),
        customer_email: form.get('customer_email'),
        delivery_method: selectedDelivery(),
        pep_store: form.get('pep_store') || '',
        quantity: Number(form.get('quantity') || 1)
      };
      try {
        const response = await fetch('/api/checkout', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
          body: JSON.stringify(payload)
        });
        const data = await response.json();
        if (!response.ok || !data.success) throw new Error(data.error || 'Could not create order.');
        if (data.mode === 'demo') {
          window.location.assign(data.payment_url);
          return;
        }
        if (data.mode === 'payfast') {
          // Fields and action URL are generated server-side; do not trust client totals.
          const formElement = document.createElement('form');
          formElement.method = 'POST';
          formElement.action = data.action;
          Object.entries(data.fields).forEach(([key, value]) => {
            const input = document.createElement('input');
            input.type = 'hidden';
            input.name = key;
            input.value = value;
            formElement.appendChild(input);
          });
          document.body.appendChild(formElement);
          formElement.submit();
          return;
        }
        throw new Error('Payment mode not recognised.');
      } catch (err) {
        error.textContent = err.message;
        submit.disabled = false;
        submit.innerHTML = 'CONTINUE TO PAYMENT <span>→</span>';
      }
    });
  }
})();
