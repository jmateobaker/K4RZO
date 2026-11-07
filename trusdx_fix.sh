#!/bin/sh
PORT=`ls -tr /dev/tty.wchusbserial[0-9]* | tail -1` 
if [ -z $PORT ]; then
	echo "No suitable USB serial port found"
	exit 1
else
	echo "Found USB serial port named ${PORT}"
fi

cat $PORT &
CAT_PID=$!

echo "Starting 'rigctld'"
## NOTE! Some versions of the (tr)uSDX use 115200 and you may 
## need to change this setting from 38400 -> 115200
rigctld --model=2028 --listen-addr=127.0.0.1 --port=7006 -s 38400 -r $PORT &
RIG_PID=$!

echo "Waiting for radio initialization to complete"
sleep 3

echo "Stopping 'cat' command"
kill $CAT_PID

echo "'rigctld' running"
wait $RIG_PID