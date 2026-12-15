/* FSN evidence supplements the saved ticket; refreshing never edits the sale. */
function fsnReferenceProducts(items, eid, currency, context = {}) {
  const priceLabels = {'1': 'Standard (Price 1)', '2': 'Premium (Price 2)', '3': 'Deluxe (Price 3)'};
  return items.map((item, index) => {
    const product = item.product;
    if (!product) return '';
    const accepted = Number.isSafeInteger(eid) && eid > 0;
    const pending = context.order_id && ['production', 'development'].includes(context.environment);
    const photo = product.image_url ? (accepted ? `/api/order/${eid}/fsn-reference/image/${index + 1}` :
      pending ? `/api/fsn/orders/${encodeURIComponent(context.order_id)}/reference-image/${index}?environment=${context.environment}` : '') : '';
    const prices = Object.entries(product.prices || {});
    return `<article class="fsn-product-reference">
      <div>${photo ? `<a href="${photo}" target="_blank" rel="noopener noreferrer" aria-label="Enlarge ${esc(product.name || item.name || 'arrangement')} photo">
        <img data-fsn-reference-image src="${photo}" loading="lazy" alt="${esc(product.name || item.name || 'FSN arrangement')}"></a>
        <p data-fsn-photo-error class="sub" hidden>Arrangement photo unavailable. The saved recipe remains below.</p>` :
        `<p class="sub">${product.image_url ? 'Photo available in the accepted POS order.' : 'No supported arrangement photo supplied.'}</p>`}</div>
      <div><h4>${esc(item.name || product.name || 'Arrangement reference')}</h4><p class="sub">FSN product ${esc(product.id)}</p>
        ${item.is_addon === true ? '<span class="pill">Add-on</span>' : ''}
        ${item.variant ? `<p class="fsn-reference-text"><strong>Selected option:</strong> ${esc(item.variant)}</p>` : ''}
        ${Number.isSafeInteger(item.price_cents) ? `<p><strong>Line price:</strong> ${esc(wireMoney(item.price_cents, currency))}</p>` : ''}
        <h5>Floral recipe</h5><div class="fsn-reference-text fsn-recipe">${esc(item.recipe || product.recipe || 'FSN has not supplied a floral recipe for this product.')}</div>
        ${prices.length ? `<details><summary>Website price references</summary><ul>${prices.map(([tier, value]) =>
          `<li>${esc(priceLabels[tier] || 'Price ' + tier)}: ${esc(currency ? wireMoney(Math.round(Number(value) * 100), currency) : value + ' (currency unspecified)')}</li>`).join('')}</ul>
          <p class="sub">Website reference prices do not change the ticket. FSN supplies one recipe; quantities are not automatically scaled by price.</p></details>` : ''}
      </div></article>`;
  }).join('');
}

function fsnReferencePanel(order) {
  const ref = order.fsn_reference;
  if (!ref) return '';
  const amount = key => esc(wireMoney(ref[key], ref.currency));
  const phone = String(ref.filler?.phone || '').replace(/[^0-9+]/g, '');
  const changed = ref.checked_at && ref.fill_cents != null && order.grand_total != null &&
    Math.round(Number(order.grand_total) * 100) !== ref.fill_cents;
  return `<section class="panel fsn-reference" id="fsn-reference-panel" aria-labelledby="fsn-reference-title">
    <div class="bar"><h3 id="fsn-reference-title">FSN order details &amp; arrangement reference</h3>
      ${!order.removed ? '<button type="button" id="fsn-reference-refresh" class="secondary">Refresh FSN details</button>' : ''}</div>
    <p class="sub">FSN #${esc(ref.order_id)} · ${ref.environment === 'development' ? 'Development' : 'Production'} ·
      ${ref.checked_at ? 'Last refreshed ' + esc(new Date(ref.checked_at).toLocaleString()) : 'Saved order information; not refreshed from FSN.'}</p>
    <p data-fsn-reference-status role="status"></p>
    <dl class="fsn-reference-summary">
      <div><dt>${ref.checked_at ? 'Latest FSN status' : 'FSN status when received'}</dt><dd>${esc(ref.status || 'Not retrieved')}</dd></div>
      <div><dt>FSN completion date</dt><dd>${esc(ref.completed_on || 'Not supplied')}</dd></div>
      <div><dt>Fill value</dt><dd>${amount('fill_cents')}</dd></div>
      <div><dt>Expected provider payout</dt><dd>${amount('payout_cents')}</dd></div>
      <div><dt>Provider charge</dt><dd>${amount('charge_cents')}</dd></div>
      <div><dt>Provider split</dt><dd>${ref.split_percent == null ? 'Not supplied' : esc(ref.split_percent) + '% to filling florist'}</dd></div>
    </dl>
    ${ref.filler?.contact || ref.filler?.phone ? `<p><strong>Filling florist contact:</strong> ${esc(ref.filler?.contact || '')}
      ${phone ? `<a href="tel:${phone}">${esc(ref.filler.phone)}</a>` : ''}</p>` : ''}
    ${ref.alternate_phone ? `<p><strong>Alternate customer phone:</strong> ${esc(ref.alternate_phone)}</p>` : ''}
    ${['Problem', 'Cancelled'].includes(ref.status) ? '<p class="notice">FSN reports an order needing review. Review it in FSN before changing the POS ticket.</p>' : ''}
    ${changed ? '<p class="notice">The provider fill value differs from the saved ticket. Review the difference; the POS amount has not changed.</p>' : ''}
    ${ref.product_reference_changed ? '<p class="notice">FSN product details have changed since this reference was saved. The original designer reference is preserved.</p>' : ''}
    <p class="sub">Provider amounts are reference information. Payments and account balances use the saved POS ledger.</p>
    ${fsnReferenceProducts(ref.products || [], order.entity_id, ref.currency) || '<p>No arrangement reference saved. Refresh FSN details to check availability.</p>'}
    </section>`;
}

function bindFsnReferenceImages(root) {
  for (const image of root.querySelectorAll('[data-fsn-reference-image]')) {
    image.onerror = () => {
      image.parentElement.hidden = true;
      const fallback = image.parentElement.nextElementSibling;
      if (fallback) fallback.hidden = false;
    };
    if (image.complete && image.naturalWidth === 0) image.onerror();
  }
}

function bindFsnReference(order) {
  const panel = document.getElementById('fsn-reference-panel');
  if (!panel) return;
  bindFsnReferenceImages(panel);
  const button = panel.querySelector('#fsn-reference-refresh');
  if (!button) return;
  button.onclick = async () => {
    if (button.disabled) return;
    button.disabled = true;
    const status = panel.querySelector('[data-fsn-reference-status]');
    status.textContent = 'Refreshing FSN reference…';
    try {
      const ref = await jpost(`/api/order/${order.entity_id}/fsn-reference/refresh`, {});
      if (!panel.isConnected) return;
      const wrapper = document.createElement('div');
      const updated = {...order, fsn_reference: ref};
      wrapper.innerHTML = fsnReferencePanel(updated);
      panel.replaceWith(wrapper.firstElementChild);
      bindFsnReference(updated);
      document.querySelector('[data-fsn-reference-status]').textContent = 'FSN reference updated. Saved ticket amounts are unchanged.';
    } catch (error) {
      if (panel.isConnected) status.textContent = error.message + ' Previously saved reference information is still available.';
    } finally { button.disabled = false; }
  };
}
