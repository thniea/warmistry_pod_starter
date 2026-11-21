document.querySelectorAll('.release-confirm').forEach(form=>{
  form.addEventListener('submit', event=>{
    const field=form.querySelector('[name=confirmation]');
    if(field?.value.trim()!=='SEND') {event.preventDefault();alert('Gõ SEND để xác nhận.');return;}
    const provider=form.dataset.provider||'xưởng';
    const confirmation=window.confirm(`Gửi đơn thật đến ${provider}? Xưởng có thể tính phí sản xuất. Nếu Teeinblue vẫn gửi đơn tự động, có nguy cơ tạo đơn trùng. Chỉ tiếp tục nếu bạn đã kiểm tra đầy đủ.`);
    if(!confirmation)event.preventDefault();
  });
});
