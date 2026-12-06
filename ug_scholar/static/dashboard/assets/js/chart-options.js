(function () {
    "use strict";

    // Apply before any page creates a chart. In particular, do not let the
    // dark theme turn Highcharts' contrasting text-outline clones white.
    Highcharts.setOptions({
        credits: { enabled: false },
        chart: {
            style: { fontFamily: 'Roboto, Arial, sans-serif' }
        },
        plotOptions: {
            series: {
                dataLabels: {
                    style: {
                        color: '#f8fafc',
                        fontSize: '12px',
                        fontWeight: '500',
                        textOutline: 'none'
                    }
                }
            }
        },
        responsive: {
            rules: [{
                condition: { maxWidth: 480 },
                chartOptions: {
                    plotOptions: {
                        pie: {
                            dataLabels: {
                                distance: 10,
                                format: '{point.name}<br/>{point.percentage:.1f} %'
                            }
                        }
                    }
                }
            }]
        }
    });
}());
