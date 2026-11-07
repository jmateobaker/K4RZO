import pyaudio

p = pyaudio.PyAudio()

print("Available audio devices:\n")
for i in range(p.get_device_count()):
    dev_info = p.get_device_info_by_index(i)
    print(f"Index {i}: {dev_info['name']}")
    print(f"  Max Inputs: {dev_info['maxInputChannels']} | Max Outputs: {dev_info['maxOutputChannels']}\n")

p.terminate()