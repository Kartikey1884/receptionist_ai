document.getElementById('callForm').addEventListener('submit', async (e) => {
    e.preventDefault();

    const phone_number = document.getElementById('phone_number').value;
    const agent = document.getElementById('agent').value;
    console.log("phone_number", phone_number)
    const responseDiv = document.getElementById('response');

    try {
      const response = await fetch('http://192.168.0.16:8000/make-call', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ phone_number, agent }),
      });

      const data = await response.json();
      console.log("data", data)

      if (response.ok) {
        responseDiv.textContent = data.message;
      } else {
        responseDiv.textContent = 'Error: ' + (data.detail || 'Unknown error');
        responseDiv.style.color = 'red';
      }
    } catch (err) {
      responseDiv.textContent = 'Network error';
      responseDiv.style.color = 'red';
    }
  });
